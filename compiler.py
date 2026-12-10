"""Rule text -> compiled rule JSON. Deterministic, no LLM, no network.

The rule language (Night Watch Rule Language §1) says a rule text means exactly
one rule, and §1.7 lists the phrasings the desk always uses. This module turns
that spoken English into the exact JSON of §1.1, locally.

Public API:
    compile_text(text)      -> {"when":..., "then":..., "stop":...}
    compile_ruleset(ruleset) -> compiled rules sorted by (priority, id), or None
"""
import json
import logging
import re

import ruleparser
from ruleparser import (DECISIONS, OPS, REASONS, ParseError, _norm, _parse_list,
                        _parse_value, _split_top_level)

log = logging.getLogger("compiler")

# ---------------------------------------------------------------- outcome ---
_REASON_PHRASES = [
    ("account takeover", "ACCOUNT_TAKEOVER"),
    ("mule activity", "MULE_ACTIVITY"),
    ("social engineering scam", "SOCIAL_ENGINEERING_SCAM"),
    ("card testing", "CARD_TESTING"),
    ("dormant reactivation", "DORMANT_REACTIVATION"),
    ("no fraud reason", "NONE"),
]

_DECISION_WORDS = [
    (r"\bapprove it\b|\bapprove the (?:payment|transaction)\b|\bapprove\b", "APPROVE"),
    (r"\bhold it (?:for the analysts)?\b|\bhold the (?:payment|transaction)\b|\bhold\b", "HOLD"),
    (r"\bdecline it\b|\bdecline the (?:payment|transaction)\b|\bdecline\b", "DECLINE"),
]

_STOP_TRUE = re.compile(r"\bdon'?t check any further rules\b|"
                        r"\bdo not check any further rules\b|"
                        r"\bstop checking\b")
_STOP_FALSE = re.compile(r"\bkeep checking the rest\b|"
                         r"\bcontinue checking\b|"
                         r"\bcheck the remaining rules\b")


def _parse_outcome(text, whole=None):
    """Extract decision, reason, freeze and stop from the rule text.

    The stop flag is always said (Rule Language §1.7), but it may sit after
    the condition: "Once that matches, don't check any further rules." So the
    whole text is searched for it, while the decision and reason are taken
    from the outcome part.
    """
    t = _norm(text)
    search = _norm(whole) if whole else t

    decision = None
    for pattern, dec in _DECISION_WORDS:
        if re.search(pattern, t):
            decision = dec
            break
    if decision is None:
        raise ParseError("no decision word in rule text")

    reason = "NONE"
    for phrase, code in _REASON_PHRASES:
        if phrase in t:
            reason = code
            break

    freeze = bool(re.search(r"\bfreeze the account\b", search))

    if _STOP_TRUE.search(search):
        stop = True
    elif _STOP_FALSE.search(search):
        stop = False
    else:
        raise ParseError("no stop flag in rule text")

    return {"decision": decision, "reason": reason, "freeze": freeze}, stop


# -------------------------------------------------------------- condition ---
_NOT_RE = re.compile(r"\bit is not the case that\b|\bnot the case that\b")


def _strip_leading_noise(frag):
    """Remove filler that carries no meaning (Rule Language §1.7)."""
    frag = re.sub(r"^\s*(?:and|but|so|then|also|plus|that|when|if|whether)\s+", "", frag,
                  flags=re.I)
    frag = re.sub(r"^(?:all of these|any one of these)\s*:\s*", "", frag, flags=re.I)
    return frag.strip()

def _split_conditions(frag):
    """Split a fragment on commas, keeping an operator phrase and its value
    in one piece.

    "is missing or null, hold it ..." must not become "is missing or null"
    and "null, hold it ...". A said list ("is one of these: "BD", "NPSB", and
    the amount is 100") ends where the next condition starts. Bracketed
    enumerations stay in one piece too: "outgoing payments (transfers, MFS
    cash-outs, card payments)".
    """
    parts = []
    buf = []
    depth = 0
    in_q = False
    i = 0
    while i < len(frag):
        ch = frag[i]
        if ch == '"':
            in_q = not in_q
            buf.append(ch)
            i += 1
            continue
        if not in_q and ch in "([":
            depth += 1
            buf.append(ch)
            i += 1
            continue
        if not in_q and ch in ")]":
            depth -= 1
            buf.append(ch)
            i += 1
            continue
        if ch == "," and not in_q and depth == 0:
            tail = _norm(frag[i:])
            sofar = _norm("".join(buf))
            # A comma right after an operator phrase is not a separator.
            if re.match(r"^\s*(?:null|none)\b", tail) and re.search(
                    r"\b(?:is missing or null|is missing|equals null|is none)\b",
                    sofar, flags=re.I):
                buf.append(ch)
                i += 1
                continue
            # A comma inside a said list is not a separator either; the list
            # ends at the "and" that starts the next condition.
            if _inside_said_list(sofar):
                buf.append(ch)
                i += 1
                continue
            parts.append("".join(buf))
            buf = []
            i += 1
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


_LIST_MARKERS = (
    "is one of", "is none of", "contains any of these", "one of these",
    "none of these",
)


def _inside_said_list(sofar):
    """True when the text so far is inside a said list of values."""
    for marker in _LIST_MARKERS:
        if marker in sofar:
            return True
    return False


def _parse_condition(text):
    """Parse a condition fragment into the rule language's JSON shape."""
    frag = _strip_leading_noise(text)
    if not frag:
        raise ParseError("empty condition")

    low = _norm(frag)

    # "not" is said once over the whole group it covers.
    m = _NOT_RE.search(low)
    if m:
        return {"not": _parse_condition(frag[m.end():])}

    # Explicitly empty groups (Rule Language §1.7).
    if re.search(r"\ball of an empty list of conditions\b", low):
        return {"all": []}
    if re.search(r"\bany of an empty list\b", low):
        return {"any": []}

    marker = _find_group_marker(low)
    if marker:
        kind, payload = marker
        children = [_parse_condition(p) for p in _split_group_members(payload)]
        return {kind: children}

    # A comma-separated list of conditions is an all-group. The comma inside
    # an operator phrase ("is missing or null, ...") is not a separator.
    chunks = [c.strip() for c in _split_conditions(frag) if c.strip()]
    if len(chunks) > 1:
        children = [_parse_condition(c) for c in chunks]
        return {"all": children}

    # A nested scope inside a member: "on top of both of those either C or D".
    # This is checked before the plain and/or split, because the scope marker
    # decides how the rest of the member is read.
    m = _SCOPE_MARKERS.search(low)
    if m and m.start() > 0:
        head = frag[:m.start()].strip(" ,;:")
        tail = frag[m.start():]
        if head:
            return {"all": [_parse_condition(head), _parse_condition(tail)]}
        return _parse_condition(tail)

    # A scope phrase at the start that is not a group marker, e.g.
    # "both of those either C or D": the "either" inside it decides the group.
    m = _SCOPE_MARKERS.match(low)
    if m:
        rest = frag[m.end():]
        kind = "any" if re.match(r"\s*either\b", _norm(rest)) else None
        if kind:
            payload = re.sub(r"^\s*either\b", "", rest, flags=re.I)
            members = _split_group_members(payload)
            return {"any": [_parse_condition(p) for p in members]}
        if not rest.strip():
            raise ParseError(f"scope marker without a condition: {frag!r}")

    # No explicit marker: split on top-level "and" / "or".
    parts = ruleparser._split_on_and_or(frag)
    if len(parts) > 1:
        seps = {sep for sep, _ in parts}
        children = [_parse_condition(p) for _, p in parts]
        if seps == {"and"}:
            return {"all": children}
        if seps == {"or"}:
            return {"any": children}
        # Mixed: "A and B or C" is not said (Rule Language §1.7 forbids a bare
        # "A and B or C"), so treat the whole thing as a conjunction.
        return {"all": children}

    try:
        return _parse_leaf_operator(frag)
    except ParseError:
        # The desk may state a boolean fact instead of comparing it.
        return _parse_state_leaf(frag)


def _find_group_marker(low):
    """Detect a grouping marker; return (kind, payload_text) or None.

    The marker may open the fragment ("both ... and ...", "either ... or ...")
    or open one member of a list ("... and on top of both of those either C
    or D"), in which case it scopes over that member only.
    """
    stripped = low.lstrip(" ,;:")
    for pat, kind in ((r"^both\b", "all"),
                      (r"^all of these\b", "all"),
                      (r"^either\b", "any"),
                      (r"^any one of these\b", "any"),
                      (r"^(?:two|three|four|five)\s+things\b", "all")):
        m = re.search(pat, stripped)
        if m:
            return kind, _payload_after(stripped, m.end())
    return None


# "on top of both of those", "of both of those" and similar introduce a
# nested scope over the rest of the member.
_SCOPE_MARKERS = re.compile(
    r"\b(?:on top of|apart from|beyond|in addition to|along with)?\s*"
    r"both of (?:those|these)\b|\bany one of (?:those|these)\b|"
    r"\beither\b|\bboth\b", re.I)


def _payload_after(low, pos):
    """Text after a group marker, minus leading noise."""
    tail = low[pos:]
    tail = re.sub(r"^[\s:,]*(?:come together|came together|all together)?[\s:,]*", "", tail)
    return tail


def _split_group_members(payload):
    """Split a group's members on commas and the final 'and'.

    Bracketed enumerations stay inside one member: "outgoing payments
    (transfers, MFS cash-outs, card payments or bill payments)".

    A member may carry its own scope marker ("... and either C or D"); the
    marker is found before the member is split on "and", so that "and" does
    not become a member of its own.
    """
    members = []
    for chunk in _split_top_level(payload):
        chunk = chunk.strip()
        if not chunk:
            continue

        # A scope marker anywhere in the chunk splits it into what comes
        # before and the nested group that follows.
        m = _SCOPE_MARKERS.search(chunk)
        if m and m.start() > 0:
            head = chunk[:m.start()].strip(" ,;:")
            # Drop a dangling conjunction: "..., and either C or D" -> head
            # ends with "and", which is not a condition of its own.
            head = re.sub(r"\b(?:and|or|but)\b[\s,]*$", "", head).strip(" ,;:")
            tail = chunk[m.start():].strip()
            if head:
                members.append(head)
            members.append(tail)
            continue

        for _sep, s in ruleparser._split_on_and_or(chunk):
            s = s.strip()
            # A dangling conjunction is not a member.
            s = re.sub(r"^(?:and|or|but)\b[\s,]*", "", s).strip(" ,;:")
            if s:
                members.append(s)
    return members


def _parse_leaf_operator(frag):
    """Parse a leaf: find the operator, then the fact and the value.

    The fact is matched against the WHOLE fragment, not just the part left of
    the operator: the window the desk said ("in the 45 minutes before this
    event") is what picks f.failed_logins_45m out of the failed-login family.
    """
    # A boolean fact said as a state ("the payee is a confirmed fraudster")
    # is not a comparison; take it before the operator search. But an
    # explicit operator still wins: "the customer's home city is missing or
    # null" is is_missing, not a state.
    op_hint = ruleparser._find_operator(_norm(frag))
    if op_hint is None or op_hint[0] != "is_missing":
        state_kw, state_val = ruleparser._match_state_fact(_norm(frag))
        if state_kw:
            return {"fact": state_kw, "op": "eq", "value": state_val}

    fact_phrase, op, value = ruleparser._split_leaf(frag)

    if op == "is_missing":
        return {"fact": _resolve_fact(fact_phrase, frag), "op": "is_missing", "value": None}

    if op in ("in", "not_in", "contains_any"):
        return {"fact": _resolve_fact(fact_phrase, frag), "op": op,
                "value": value}

    return {"fact": _resolve_fact(fact_phrase, frag), "op": op, "value": value}


def _parse_state_leaf(frag):
    """Parse a leaf that says a boolean fact's state, not a comparison.

    "it's a transfer to a payee they have never paid before" is
    counterparty.is_new being true (Rule Language §1.7: booleans are said as
    true / false).
    """
    kw, val = ruleparser._match_state_fact(frag)
    if kw:
        return {"fact": kw, "op": "eq", "value": val}
    raise ParseError(f"no operator or state in leaf: {frag!r}")


def _resolve_fact(phrase, whole=None):
    """Map the left-hand side of a leaf onto a keyword of the table.

    `whole` is the complete fragment; it is searched too, because the window
    the desk said lives outside the operator's left side.

    Order matters: a built-in fact ("a payee they have never paid before")
    beats everything; then a feature, because a feature phrase is the more
    specific wording ("the sum of the amounts of outgoing payments"); then an
    event field ("the memo").
    """
    p = _norm(phrase)
    context = _norm(whole) if whole else p
    if not p and not context:
        raise ParseError("no fact phrase")

    # A built-in fact, said as a state or as a comparison.
    kw = ruleparser._match_builtin(p) or ruleparser._match_builtin(context)
    if kw:
        return kw

    # A feature: "the number of outgoing payments ... in the 10 minutes".
    matched = ruleparser._match_feature(context)
    if matched and matched[0]:
        return matched[0]
    matched = ruleparser._match_feature(p)
    if matched and matched[0]:
        return matched[0]

    # An event field: "the memo", "the amount", "the rail".
    kw = ruleparser._match_event(p)
    if kw:
        return kw
    kw = ruleparser._match_event(context)
    if kw:
        return kw

    # A rule that mentions something the table does not define (a risk score,
    # a count over a window the table does not have) reads a missing fact.
    # Never compute it yourself (Rule Language §1.6.5).
    return _undefined_fact(p)


# Facts the table does not define are named under this prefix so that the
# engine reads them as missing instead of computing them (Rule Language §1.6.5).
UNDEFINED_FACT_PREFIX = "f.undefined."


def _undefined_fact(phrase):
    """Name a fact the table does not define, so it always reads as missing."""
    slug = re.sub(r"[^a-z0-9]+", "_", phrase.strip()).strip("_")
    return UNDEFINED_FACT_PREFIX + (slug or "unknown")


# ------------------------------------------------------------------ public ---
def _split_condition_and_outcome(text):
    """Split the rule text into its condition part and its outcome part.

    The outcome always uses fixed words (Rule Language §1.7), so the earliest
    decision word marks the boundary. Two shapes occur:

      condition first:  "<condition>, then decline it as ..., ..."   -> cut at
                         the decision word.
      outcome first:    "Decline it as ... when <condition>."         -> the
                         condition is everything after "when".

    A trailing stop clause ("Once that matches, don't check any further
    rules.") belongs to the outcome, not to the condition.
    """
    best = None
    for pattern, _dec in _DECISION_WORDS:
        for m in re.finditer(pattern, text, flags=re.I):
            if best is None or m.start() < best:
                best = m.start()
    if best is None:
        raise ParseError("no decision word in rule text")

    cond = text[:best]
    outcome = text[best:]

    # "..., then decline it ..." -> the "then" is not part of the condition.
    cond = re.sub(r"[\s,]*\b(?:then|and|but|so)\b[\s,]*$", "", cond)

    if not cond.strip():
        # Outcome first. The condition follows the "when".
        m = re.search(r"\bwhen\b", outcome, flags=re.I)
        if m:
            cond = outcome[m.end():]
            outcome = outcome[:m.end()]
        else:
            cond = outcome
    else:
        # Condition first, but the outcome may still carry a "when" clause
        # that belongs to the condition ("... when three things: ...").
        pass

    # A trailing stop clause is not part of the condition.
    cond = _cut_stop_clause(cond)

    # Trailing punctuation left by the cut.
    cond = cond.rstrip(" ,;:")

    return cond, outcome


def _cut_stop_clause(cond):
    """Remove a trailing "Once that matches, ..." stop clause."""
    m = re.search(r"\bonce (?:that|this|the \w+) matches\b", cond, flags=re.I)
    if m:
        return cond[:m.start()].strip(" ,;:")
    m = re.search(r"\b(?:and|then)?\s*(?:don'?t check any further rules|"
                  r"do not check any further rules|keep checking the rest|"
                  r"continue checking)\b", cond, flags=re.I)
    if m:
        return cond[:m.start()].strip(" ,;:")
    return cond


def compile_rule_text(text):
    """Compile one rule text into {"when":..., "then":..., "stop":...}."""
    if not isinstance(text, str) or not text.strip():
        raise ParseError("empty rule text")

    cond_text, outcome_text = _split_condition_and_outcome(text)
    then, stop = _parse_outcome(outcome_text, whole=text)
    when = _parse_condition(cond_text)
    return {"when": when, "then": then, "stop": stop}


# ----------------------------------------------------------------- checks ---
def valid_cond(c, depth=0):
    """Structural check of a compiled condition."""
    if not isinstance(c, dict) or depth > 12:
        return False
    if "all" in c:
        return isinstance(c["all"], list) and all(valid_cond(x, depth + 1) for x in c["all"])
    if "any" in c:
        return isinstance(c["any"], list) and all(valid_cond(x, depth + 1) for x in c["any"])
    if "not" in c:
        return valid_cond(c["not"], depth + 1)
    if not isinstance(c.get("fact"), str) or c.get("op") not in OPS:
        return False
    if c["op"] in ("in", "not_in", "contains_any") and not isinstance(c.get("value"), list):
        return False
    if c["op"] == "is_missing":
        return c.get("value") is None
    if c["op"] in ("eq", "neq") and isinstance(c.get("value"), (list, dict)):
        return False
    return True


def valid_rule(r):
    """Structural check of a compiled rule."""
    if not isinstance(r, dict) or not valid_cond(r.get("when")):
        return False
    th = r.get("then")
    if not isinstance(th, dict) or th.get("decision") not in DECISIONS \
            or th.get("reason") not in REASONS:
        return False
    th["freeze"] = bool(th.get("freeze", False))
    return isinstance(r.get("stop"), bool)


def compile_text(text):
    """Compile one rule text. Raises ParseError when it cannot."""
    out = compile_rule_text(text)
    if not valid_rule(out):
        raise ParseError(f"compiled rule failed validation: {json.dumps(out)}")
    return out


async def compile_ruleset(ruleset):
    """Return the compiled enabled rules sorted by (priority, id), or None.

    None means the ruleset could not be compiled, so the caller answers
    422 COMPILATION_FAILED (Rule Language §1.8).
    """
    rules = ruleset.get("rules") or []
    enabled = [r for r in rules if r.get("enabled")]

    out = []
    for r in enabled:
        try:
            if "when" in r:            # precompiled (local tests)
                c = {k: r[k] for k in ("when", "then", "stop")}
                if not valid_rule(c):
                    log.warning("precompiled rule %s is invalid", r.get("id"))
                    return None
            else:
                c = compile_text(r["text"])
        except Exception as e:
            log.error("rule %s failed to compile: %s", r.get("id"), e)
            return None
        out.append({"id": r["id"], "priority": r["priority"], **c})

    out.sort(key=lambda r: (r["priority"], r["id"]))
    for r in out:
        log.info("compiled %s: %s", r["id"],
                 json.dumps({k: r[k] for k in ("when", "then", "stop")}))
    return out
