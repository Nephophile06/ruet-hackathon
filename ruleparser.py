"""Deterministic English -> rule JSON parser (Rule Language §1.7 wording conventions).

No LLM, no network. Each rule text is matched against the keyword table by
recognising the desk's published phrasings. Parsing is phrase-driven: we look
for the operator phrases first, then map the fact phrase around them onto a
keyword from features.py.

Conventions encoded here (Rule Language §1.7):
  Boundaries  gte: "X or more", "at least X"; lte: "X or less", "no more than X";
              gt: "more than X"; lt: "less than X".
  Not/missing neq: "is not equal to", "is something other than";
              not: "it is not the case that ..."; is_missing: "is missing or null".
  Lists       "is one of" -> in; "is none of" -> not_in; "contains any of these,
              ignoring case" -> contains_any; empty list/group said explicitly.
  Grouping    "both ... and ...", "either ... or ...", "all of these: ...",
              "any one of these: ...", "three things: ...".
  Outcome     decision / reason / freeze / stop words are fixed.
"""
import re

from features import BUILTINS, FEATURES

DECISIONS = ("APPROVE", "HOLD", "DECLINE")
REASONS = ("ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
           "CARD_TESTING", "DORMANT_REACTIVATION", "NONE")

OPS = ("eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing")


class ParseError(ValueError):
    """The text could not be compiled into exactly one rule."""


# --------------------------------------------------------------------------
# text helpers
# --------------------------------------------------------------------------
def _norm(s):
    """Lower-case, NFC-normalise, collapse whitespace.

    Quoted spans keep their case, spacing and Bangla: the desk says an open
    text value exactly, inside double quotes (Rule Language §1.7).
    """
    if s is None:
        return ""
    s = s.replace("’", "'").replace("‘", "'")
    s = s.replace("“", '"').replace("”", '"')
    s = s.replace("–", "-").replace("—", "-")
    s = re.sub(r"\s+", " ", s)
    s = s.strip()

    # Protect quoted spans, lower-case the rest, then restore.
    parts = re.split(r'("[^"]*")', s)
    out = []
    for part in parts:
        if part.startswith('"') and part.endswith('"') and len(part) >= 2:
            out.append(part)
        else:
            out.append(part.lower())
    return "".join(out)


def _find_all(text, needle):
    """All (start, end) spans of needle in text, non-overlapping."""
    out = []
    i = text.find(needle)
    while i >= 0:
        out.append((i, i + len(needle)))
        i = text.find(needle, i + len(needle))
    return out


# --------------------------------------------------------------------------
# value literals
# --------------------------------------------------------------------------
_BOOL = {"true": True, "false": False, "yes": True, "no": False}


def _parse_value(raw):
    """Parse one value literal as the desk speaks it.

    Accepts: 50000, -5, true/false, null, "quoted text" (case/spaces/Bangla kept),
    and type-naming prefixes "the number 1" / "the string "7000"".

    The desk follows a number with units ("50000 Taka", "60 minutes"), so a
    numeric literal is read off the front of the fragment.
    """
    t = raw.strip()
    t = re.sub(r"^(?:the\s+)?(?:number|integer)\s+", "", t, flags=re.I).strip()
    t = re.sub(r"^(?:the\s+)?string\s+", "", t, flags=re.I).strip()
    t = re.sub(r"^the\s+", "", t, flags=re.I).strip()

    if len(t) >= 2 and t[0] == '"' and t[-1] == '"':
        return t[1:-1]

    # A quoted string anywhere in the fragment is the value.
    m = re.search(r'"([^"]*)"', t)
    if m:
        return m.group(1)

    low = t.lower()
    if low in _BOOL:
        return _BOOL[low]
    if low == "null":
        return None

    m = re.match(r"-?\d+", t)
    if m:
        return int(m.group(0))

    # A bare word used as a value (e.g. an enum said in plain words).
    m = re.match(r"[A-Za-z_][\w+\-]*", t)
    if m:
        return _map_enum_value(m.group(0))

    return t


def _parse_list(raw):
    """Parse the elements of a said list, in order."""
    parts = _split_top_level(raw)
    return [_parse_value(p) for p in parts if p.strip()]


def _split_top_level(raw, sep=","):
    """Split on `sep` at the top level: not inside quotes, not inside brackets.

    Parentheses matter: the desk enumerates event kinds in brackets, as in
    "outgoing payments (transfers, MFS cash-outs, card payments or bill
    payments)", and that whole bracket is one noun phrase, not a list of
    conditions.
    """
    out, buf, in_q, depth = [], [], False, 0
    for ch in raw:
        if ch == '"':
            in_q = not in_q
            buf.append(ch)
        elif not in_q and ch in "([":
            depth += 1
            buf.append(ch)
        elif not in_q and ch in ")]":
            depth -= 1
            buf.append(ch)
        elif ch == sep and not in_q and depth == 0:
            out.append("".join(buf))
            buf = []
        else:
            buf.append(ch)
    out.append("".join(buf))
    return out


def _strip_brackets(s):
    """Remove one layer of surrounding brackets/parentheses."""
    s = s.strip()
    while len(s) >= 2 and s[0] in "([" and s[-1] in ")]":
        s = s[1:-1].strip()
    return s


# --------------------------------------------------------------------------
# enum vocabularies said in plain words (Rule Language §1.7)
# --------------------------------------------------------------------------
RAIL_WORDS = {
    "npsb": "NPSB", "beftn": "BEFTN", "rtgs": "RTGS", "internal": "INTERNAL",
}
SEGMENT_WORDS = {
    "student": "STUDENT", "students": "STUDENT",
    "salaried": "SALARIED", "salaried employees": "SALARIED",
    "business": "BUSINESS", "business customers": "BUSINESS",
    "elderly": "ELDERLY", "elderly customers": "ELDERLY", "senior citizens": "ELDERLY",
    "expat family": "EXPAT_FAMILY", "expatriate families": "EXPAT_FAMILY",
    "general": "GENERAL", "general customers": "GENERAL",
}
AGE_BAND_WORDS = {
    "18-25": "18-25", "26-35": "26-35", "36-45": "36-45", "46-59": "46-59",
    "60+": "60+", "60 or more": "60+", "aged 60 or more": "60+",
    "aged 60 or older": "60+", "60 and over": "60+",
}
ENTRY_MODE_WORDS = {
    "online": "ONLINE", "pos": "POS", "point of sale": "POS",
}
VERDICT_WORDS = {"fraud": "FRAUD", "legit": "LEGIT", "legitimate": "LEGIT"}

# Ordered: the first vocabulary whose word appears wins.
_ENUM_VOCABS = (
    (RAIL_WORDS, "rail"),
    (SEGMENT_WORDS, "segment"),
    (AGE_BAND_WORDS, "age_band"),
    (ENTRY_MODE_WORDS, "entry_mode"),
    (VERDICT_WORDS, "verdict"),
)


def _map_enum_words(text):
    """Replace plain-word enum mentions with their published codes.

    The text is matched case-insensitively but the published code is what
    goes into the rule, so "elderly customers" becomes "ELDERLY".
    """
    for vocab, kind in _ENUM_VOCABS:
        for word in sorted(vocab, key=len, reverse=True):
            code = vocab[word]
            pattern = re.compile(r"(?<![\w\"-])" + re.escape(word) + r"(?![\w-])", re.I)
            text = pattern.sub(code, text)
    return text


def _map_enum_value(value):
    """Map a plain-word value onto its published code, if it is one."""
    if not isinstance(value, str):
        return value
    low = value.lower()
    for vocab, _kind in _ENUM_VOCABS:
        if low in vocab:
            return vocab[low]
    return value


# --------------------------------------------------------------------------
# fact phrases -> keyword
# --------------------------------------------------------------------------
# Each entry: keyword -> list of trigger substrings, most specific first.
# Matching is done on the normalised text; the longest trigger wins.

_BUILTIN_PHRASES = {
    "account.balance": [
        "available balance", "balance of the account", "account balance",
        "what the customer could still spend", "remaining balance",
    ],
    "txn.hour": [
        "hour of the day", "hour on the clock", "time of the day", "hour of the night",
        "the hour", "clock hour",
    ],
    "txn.geo_is_home": [
        "made in the customer's home city",
        "in the customer's home city",
        "at the customer's home city",
        "is the customer's home city",
        "same as the customer's home",
        "event was made in the customer's home",
        "home geo", "home location",
    ],
    "txn.amount_pct_of_monthly_avg": [
        "percent of the customer's average monthly", "percentage of the average monthly",
        "of the customer's average monthly outgoing", "as a percentage of the monthly average",
        "percent of average monthly", "percentage of the customer's average monthly",
    ],
    "counterparty.is_new": [
        "payee they have never paid before", "payee this customer has never paid before",
        "payee the customer has never paid before", "never paid this payee before",
        "never paid the payee before", "has never paid this payee before",
        "never paid before", "payee is new", "new payee",
    ],
    "counterparty.first_seen_days": [
        "days since the customer first paid this payee",
        "days since first paying this payee",
        "days since the customer first paid the payee",
        "days ago the customer first paid this payee",
        "first paid this payee", "days since the payee was first paid",
        "first paid the payee", "first paid this account",
        "the customer first paid the payee", "the customer first paid this payee",
    ],
    "counterparty.confirmed_fraud": [
        "payee is a confirmed fraudster", "payee has been confirmed as a fraudster",
        "payee confirmed as a fraudster", "confirmed fraudster",
        "known fraudster", "payee is a fraudster",
    ],
    "counterparty.mins_since_beneficiary_add": [
        "minutes since the customer last added this payee as a beneficiary",
        "minutes since the payee was added as a beneficiary",
        "minutes since the customer added this payee as a beneficiary",
        "since the customer last added this payee as a beneficiary",
        "added as a beneficiary", "added the payee as a beneficiary",
    ],
}

# Event fields: the dotted path plus the plain phrase the desk uses.
_EVENT_PHRASES = {
    "event.type": ["the type of the event", "event type"],
    "event.amount": ["the amount of the event", "the amount", "amount"],
    "event.account_id": ["the customer's own account", "own account", "the account"],
    "event.customer.id": ["the customer's id", "customer id"],
    "event.customer.segment": ["the customer's segment", "customer segment", "segment"],
    "event.customer.age_band": ["the customer's age band", "age band"],
    "event.customer.account_age_days": [
        "days since the account was opened", "the customer's account is",
        "account is", "account age", "age of the account",
    ],
    "event.customer.last_active_days": [
        "days since the customer was last active", "days since last activity",
        "last active days", "has not been active", "not been active for",
        "inactive for", "since the customer last used the account",
        "last activity in days", "activity in days",
    ],
    "event.customer.avg_monthly_out": [
        "average monthly outgoing", "average monthly out", "monthly outgoing average",
    ],
    "event.customer.home_geo": ["the customer's usual city", "usual city", "home city"],
    "event.geo": ["where this event was made", "where the event was made", "the city"],
    "event.device_id": ["the device used", "the device"],
    "event.rail": ["the transfer rail", "the rail", "sent by"],
    "event.memo": ["the memo", "memo", "the note"],
    "event.counterparty.account_id": ["the payee's account", "payee account"],
    "event.counterparty.bank": ["the payee's bank", "payee bank"],
    "event.counterparty.name": ["the payee's name", "payee name"],
    "event.counterparty.first_seen": [
        "the date the customer first paid this payee", "first seen",
    ],
    "event.agent_id": ["the mfs agent", "the agent", "agent id"],
    "event.card_id": ["the card used", "the card"],
    "event.merchant.id": ["the merchant"],
    "event.merchant.category": ["what the merchant sells", "merchant category"],
    "event.merchant.country": ["the merchant's country", "merchant country"],
    "event.entry_mode": ["how the card was used", "entry mode"],
    "event.biller_category": ["what kind of bill", "biller category"],
    "event.source": ["who paid the salary", "the source"],
    "event.source_country": ["where the remittance came from", "source country"],
    "event.success": ["whether the login worked", "whether the login succeeded",
                      "login succeeded", "login was successful"],
    "event.old_device_id": ["the device before the change", "old device"],
    "event.new_device_id": ["the device after the change", "new device"],
    "event.method": ["how the password was reset", "reset method", "the method"],
    "event.beneficiary.account_id": ["the account saved as a payee", "saved payee account"],
    "event.beneficiary.bank": ["the saved payee's bank", "saved payee bank"],
    "event.beneficiary.name": ["the saved payee's name", "saved payee name"],
    "event.ref_seq": ["the seq of the earlier event", "referenced seq"],
    "event.verdict": ["the verdict"],
}

# Ambiguous feature families resolved by the window the desk said.
_FEATURE_FAMILY = {
    "failed": ("f.failed_25m", "f.failed_logins_20m", "f.failed_logins_30m",
               "f.failed_logins_45m", "f.failed_logins_60m"),
    "card_pay": ("f.card_30m", "f.card_cnt_5m", "f.card_count_10m",
                 "f.card_txn_15m", "f.small_card_10m",
                 "f.card_max_30m", "f.card_max_120m"),
    "cash": ("f.cash_count_60m", "f.cash_max_45m", "f.cashouts_10m"),
    "bills": ("f.bills_20m",),
    "senders": ("f.cp_senders_30m", "f.payers_60m", "f.senders_15m",
                "f.senders_to_cp_60m"),
    "agents": ("f.agents_90m",),
    "devices": ("f.devices_60m", "f.dev_big_60m", "f.dev_fail_30m"),
    "device_keyed": ("f.dev_big_60m", "f.dev_fail_30m"),
    "people": ("f.dev_people_60m",),
    "memo": ("f.last_memo", "f.last_out_memo"),
    "reset_method": ("f.last_reset_method",),
    "reset": ("f.mins_since_reset",),
    "new_device": ("f.new_device",),
    "sim_swap": ("f.mins_since_sim_swap",),
    "device_change": ("f.mins_since_device_change",),
    "login": ("f.mins_since_login", "f.mins_since_fail"),
    "customer_keyed": ("f.cust_amt_60m",),
    "outgoing": ("f.out_count_10m", "f.out_count_15m", "f.out_count_20m",
                 "f.out_count_25m", "f.out_count_30m", "f.out_cnt_60m",
                 "f.out_sum_15m", "f.out_sum_30m", "f.out_sum_60m",
                 "f.out_sum_90m", "f.out_sum_30m_inc",
                 "f.out_new_sum_90m",
                 "f.mins_since_out"),
    "transfer": ("f.tr_max_60m",),
    "max_transfer": ("f.tr_max_60m",),
}


def _windows_for(keyword):
    """Minutes embedded in a feature keyword, e.g. f.out_count_10m -> 10."""
    m = re.search(r"_(\d+)m$", keyword)
    return int(m.group(1)) if m else None


# --------------------------------------------------------------------------
# operator phrases
# --------------------------------------------------------------------------
_OP_PHRASES = [
    # (regex, op) -- order matters, longest/most specific first.
    (r"\bis missing or null\b", "is_missing"),
    (r"\bis not equal to\b", "neq"),
    (r"\bis something other than\b", "neq"),
    (r"\bis none of\b", "not_in"),
    (r"\bis one of\b", "in"),
    (r"\bcontains any of these\b", "contains_any"),
    (r"\bat least\b", "gte"),
    (r"\bno more than\b", "lte"),
    (r"\bor more\b", "gte"),
    (r"\bor less\b", "lte"),
    (r"\bmore than\b", "gt"),
    (r"\bless than\b", "lt"),
    (r"\bequals\b", "eq"),
    (r"\bis exactly\b", "eq"),
    (r"\bis\b", "eq"),
]

# Operator phrases that carry the comparison. A bare "is" only counts when
# no boundary phrase is present, so "the amount is 50000 or more" is gte.
_STRONG_OPS = ("is_missing", "neq", "not_in", "in", "contains_any",
               "gte", "lte", "gt", "lt")


def _find_operator(text):
    """Return (op, start, end) of the operator phrase, or None.

    Boundary phrases ("or more", "at least") win over a bare "is": the desk
    says "the amount is 50000 Taka or more", and that is gte, not eq.

    The number a boundary phrase compares against may sit on either side of
    it: "2 or more times" puts it before, "60 minutes ago or less" puts the
    number before too, but "no more than 5" puts it after. The returned
    span is only the operator phrase; the caller finds the value.
    """
    best = None
    for pattern, op in _OP_PHRASES:
        m = re.search(pattern, text)
        if not m:
            continue
        # Keep the earliest match; among equals, prefer the stronger operator.
        if best is None or m.start() < best[1]:
            best = (op, m.start(), m.end())
        elif m.start() == best[1] and op in _STRONG_OPS and best[0] not in _STRONG_OPS:
            best = (op, m.start(), m.end())

    # If a bare "is" was chosen but a boundary phrase appears later in the
    # same fragment, the boundary phrase is the real operator.
    if best is not None and best[0] == "eq":
        for pattern, op in _OP_PHRASES:
            if op not in _STRONG_OPS:
                continue
            m = re.search(pattern, text)
            if m and m.start() > best[1]:
                return (op, m.start(), m.end())
    return best


# Operators whose number the desk puts BEFORE the phrase.
_NUM_BEFORE = ("gte", "lte", "gt", "lt")


def _split_leaf(text):
    """Split a leaf into (fact_phrase, op, value) using the operator phrase.

    For a boundary phrase the compared number is taken from the side the
    desk used it on: "2 or more times" -> 2, "no more than 5" -> 5.

    The offsets come from the normalised text, so the slicing is done on the
    normalised text too.
    """
    low = _norm(text)
    op_info = _find_operator(low)
    if op_info is None:
        raise ParseError(f"no operator in leaf: {text!r}")
    op, op_start, op_end = op_info

    left = low[:op_start]
    right = low[op_end:]

    if op == "is_missing":
        # The phrase is "is missing or null"; nothing follows it.
        return left, op, None
    if op in ("in", "not_in", "contains_any"):
        return left, op, _split_list_value(right)
    if op in _NUM_BEFORE:
        # Prefer a number immediately before the phrase.
        m = re.search(r"(-?\d+)\s*$", left)
        if m:
            value = int(m.group(1))
            fact = left[:m.start()]
            return fact, op, value
        # "60 minutes ago or less": the number sits before "minutes ago".
        m = re.search(r"(-?\d+)\s+\w+(?:\s+\w+)?\s*$", left)
        if m:
            value = int(m.group(1))
            fact = left[:m.start()]
            return fact, op, value
        # Otherwise the number follows the phrase ("no more than 5").
        m = re.match(r"\s*(-?\d+)", right)
        if m:
            fact = left
            return fact, op, int(m.group(1))
        # Fall back to a word value.
        return left, op, _parse_value(right)

    # eq / neq: the value follows.
    return left, op, _parse_value(right)


def _split_list_value(right):
    """The values of a said list, up to the end of the list.

    "one of these: "BD", "NPSB", and the amount is 100" -> the list stops at
    the "and" that starts the next condition. "contains any of these, ignoring
    case: "bonus", "gift"" -> the "ignoring case" clause is part of the
    operator, not of the values.
    """
    text = right.strip()

    # "contains any of these, ignoring case: ..." -> drop the case clause.
    text = re.sub(r"^\s*,?\s*ignoring case\b\s*:?", "", text, flags=re.I)
    text = text.lstrip(" ,:;")

    # "is one of these: ..." / "is none of these: ..." -> the marker word
    # "these" introduces the list, it is not a value of it.
    text = re.sub(r"^\s*(?:these|those)\b\s*:?", "", text, flags=re.I)
    text = text.lstrip(" ,:;")

    values = []
    for chunk in _split_top_level(text):
        chunk = chunk.strip()
        if not chunk:
            continue
        # A list ends where the next condition starts: "..., and <something>".
        # The next condition is a new clause, not a list element.
        m = re.match(r"^(.*?)\s*,\s*(?:and|but)\s+(?=[a-z\"'(])", chunk, flags=re.I)
        if not m:
            m = re.match(r"^(.*?)\s+(?:and|but)\s+(?=[a-z\"'(])", chunk, flags=re.I)
        if m and m.group(1).strip():
            chunk = m.group(1)
        # "one of an empty list of values, which is never true" -> no values.
        if re.search(r"\bempty list\b", chunk, flags=re.I):
            return []
        # The list ends where the rule's outcome starts: "RTGS, BEFTN, decline
        # it as mule activity" -> "decline" is not a value.
        chunk = _cut_at_outcome(chunk)
        if not chunk:
            continue
        values.append(_parse_value(chunk))
    return values


# The words that open the outcome of a rule (Rule Language §1.7). A said list
# ends where the outcome begins.
_OUTCOME_START = re.compile(
    r"\s*(?:,|\b)\s*(?:approve|hold|decline)\b\s*(?:it|the\s+(?:payment|transaction))\b",
    flags=re.I)


def _cut_at_outcome(chunk):
    """Trim a list chunk where the rule's outcome starts."""
    m = _OUTCOME_START.search(chunk)
    if m and m.start() > 0:
        return chunk[:m.start()].strip(" ,;:")
    return chunk


# --------------------------------------------------------------------------
# the fact phrase around an operator
# --------------------------------------------------------------------------
def _lookup_fact(phrase):
    """Map a fact phrase onto a keyword of the table, or None."""
    p = _norm(phrase)
    if not p:
        return None

    # Explicitly undefined quantity -> reads as missing (Rule Language §1.6.5).
    return None


def _match_builtin(phrase):
    p = _norm(phrase)
    best, best_len = None, 0
    for kw, triggers in _BUILTIN_PHRASES.items():
        for tr in triggers:
            if tr in p and len(tr) > best_len:
                best, best_len = kw, len(tr)
    return best


# Facts that are booleans, said as a state rather than as a comparison:
# "it's a transfer to a payee they have never paid before" means
# counterparty.is_new is true.
_STATE_FACTS = [
    (re.compile(r"\bnever paid\b|\bnew payee\b|\bpayee is new\b"),
     "counterparty.is_new", True),
    (re.compile(r"\bconfirmed fraudster\b|\bknown fraudster\b|\bis a fraudster\b|"
                r"\bconfirmed as a fraudster\b"),
     "counterparty.confirmed_fraud", True),
    # The customer's own usual city, said plainly.
    (re.compile(r"\bcustomer's home city\b|\bcustomer's usual city\b|"
                r"\bcustomer's home geo\b|\bcustomer's usual district\b"),
     "event.customer.home_geo", True),
]


def _match_state_fact(phrase):
    """Return (keyword, value) for a boolean fact said as a state, else None."""
    p = _norm(phrase)
    for pat, kw, val in _STATE_FACTS:
        if pat.search(p):
            return kw, val
    return None, None


def _match_event(phrase):
    p = _norm(phrase)
    best, best_len = None, 0
    for kw, triggers in _EVENT_PHRASES.items():
        for tr in triggers:
            if tr in p and len(tr) > best_len:
                best, best_len = kw, len(tr)
    return best


def _says_filter(p):
    """True when the desk named a filter on the events being counted.

    The keyword table defines some features by a filter on the event
    ("whose event.amount is at most 100"), and the desk says that filter in
    words: "small card payments", "whose amount is at most 100", "of at most
    100 Taka".
    """
    return bool(re.search(
        r"\bsmall\b"
        r"|\bnew\s+payees?\b"
        r"|\bnever\s+paid\b"
        r"|\bpayees?\s+(?:they|the\s+customer)\s+(?:has|have)\s+never\s+paid\b"
        r"|\bwhose\s+(?:event\.)?amount\b"
        r"|\bamount\s+is\s+(?:at\s+most|no\s+more\s+than|at\s+least|"
        r"100\s+or\s+less|100\s+or\s+more)\b"
        r"|\bof\s+(?:at\s+most|no\s+more\s+than|at\s+least)\s+\d"
        r"|\bthat\s+is\s+(?:at\s+most|no\s+more\s+than|at\s+least)\s+\d",
        p))


def _match_feature(phrase):
    """Return (keyword, window) for a feature phrase, or (None, None).

    The window the desk said disambiguates the family: "failed to log in 2 or
    more times in the 45 minutes before this event" is f.failed_logins_45m.
    """
    p = _norm(phrase)

    # Pull out any window the desk said, e.g. "in the 10 minutes before".
    wins = [int(x) for x in re.findall(r"(\d+)\s*minutes?\b", p)]
    window = wins[0] if wins else None

    # Which family of feature is this? Look at the distinctive wording.
    family = _feature_family(p)
    if family is None:
        return None, None

    cands = list(family)
    if window is not None:
        by_win = [k for k in cands if _windows_for(k) == window]
        if by_win:
            cands = by_win

    # Distinguish within the window by wording (count / largest / sum).
    if len(cands) > 1:
        if re.search(r"\blargest\b|\bbiggest\b|\bmaximum\b|\bhighest\b", p):
            cands = [k for k in cands if FEATURES[k]["kind"] == "max"] or cands
        elif re.search(r"\bsum\b|\btotal\b|\bcombined\b|\baltogether\b", p):
            cands = [k for k in cands if FEATURES[k]["kind"] == "sum"] or cands
        elif re.search(r"\bdifferent\b|\bdistinct\b", p):
            cands = [k for k in cands if FEATURES[k]["kind"] == "distinct"] or cands
        elif re.search(r"\bnumber of\b|\bcount\b|\bhow many\b", p):
            cands = [k for k in cands if FEATURES[k]["kind"] == "count"] or cands

    # f.out_sum_30m_inc is the one that includes the current event.
    if len(cands) > 1:
        inc = [k for k in cands if FEATURES[k]["inc"]]
        non = [k for k in cands if not FEATURES[k]["inc"]]
        if len(inc) == 1 and non:
            if re.search(r"\bincluding\b|\bwith this one\b|\bplus this\b|\bthis one too\b|"
                         r"\bcounting this\b|\binclusive of this\b", p):
                cands = inc
            else:
                cands = non

    # Two features can differ only by their filter: "the number of card
    # payments ... in the 10 minutes" is f.card_count_10m, but "the number of
    # card payments whose amount is at most 100 ... in the 10 minutes" is
    # f.small_card_10m (Rule Language §1.6, keyword table).
    if len(cands) > 1:
        filtered = [k for k in cands if FEATURES[k]["filt"] is not None]
        plain = [k for k in cands if FEATURES[k]["filt"] is None]
        if len(filtered) == 1 and plain:
            if _says_filter(p):
                cands = filtered
            else:
                cands = plain

    if len(cands) == 1:
        return cands[0], window

    # More than one candidate with the same window: prefer the one whose
    # keyword name the text mentions directly, else the first.
    for k in cands:
        if k in p:
            return k, window
    return cands[0], window


# Wording that identifies each feature family. Order matters: the more
# specific wording is tested first, so "outgoing payments (transfers, MFS
# cash-outs, card payments or bill payments)" is an outgoing-payment feature
# and not a card-payment one.
_FAMILY_TRIGGERS = [
    # Features keyed by the device: the desk names the device they share.
    # This wording is more specific than "outgoing payments" or "failed
    # logins", so it is tested first.
    ("device_keyed", re.compile(r"\bof the same device\b|\bfrom the same device\b|"
                                r"\bon the same device\b|\bthat device\b")),
    ("outgoing", re.compile(r"\boutgoing payments?\b")),
    ("failed", re.compile(r"\bfailed to log in\b|\bfailed logins?\b|"
                          r"\bunsuccessful logins?\b|\blogin attempts that failed\b")),
    ("card_pay", re.compile(r"\bcard payments?\b|\bcard transaction")),
    ("cash", re.compile(r"\bmfs cash-?outs?\b|\bcash-?outs?\b|\bcash withdrawals?\b")),
    ("bills", re.compile(r"\bbill payments?\b|\bbills paid\b")),
    ("senders", re.compile(r"\bsending accounts?\b|\bsenders?\b|\bdifferent accounts?\s+"
                            r"(?:sent|paid)\b|\bwho sent\b")),
    ("agents", re.compile(r"\bdifferent mfs agents?\b|\bdistinct mfs agents?\b|"
                          r"\bnumber of agents?\b|\bhow many agents\b")),
    ("devices", re.compile(r"\bdifferent devices?\b|\bdistinct devices?\b|"
                           r"\bnumber of devices?\b|\bhow many devices\b")),
    ("people", re.compile(r"\bdifferent customers?\b|\bdistinct customers?\b|"
                          r"\bnumber of (?:different )?customers?\b|\bhow many customers?\b")),
    ("memo", re.compile(r"\bmemo of the latest\b|\blatest earlier .{0,40}\bmemo\b|"
                        r"\blast .{0,30}\bmemo\b|\bmemo of the\b")),
    ("reset_method", re.compile(r"\bmethod of the latest\b|\blatest earlier .{0,40}\bmethod\b|"
                                r"\breset method\b|\bmethod the password was reset\b")),
    # Minutes since a password reset. Tested before "login", because a reset
    # is spoken about in the same breath as a login.
    ("reset", re.compile(r"\bsince the (?:last|latest)\s+password\s+reset\b|"
                         r"\bsince the password was reset\b|"
                         r"\bsince the customer's password reset\b|"
                         r"\bminutes since the .*password reset\b")),
    ("new_device", re.compile(r"\bnew device\b")),
    ("sim_swap", re.compile(r"\bsim\b")),
    ("device_change", re.compile(r"\bdevice change\b")),
    ("login", re.compile(r"\bsuccessful login\b|\blogged in\b|\blogin\b")),
    # Amounts the same customer moved. "of the same customer" is the wording.
    ("customer_keyed", re.compile(r"\bof the same customer\b|\bfrom the same customer\b|"
                                  r"\bon the same customer\b")),
    # The transfer-amount feature. A bare "transfer" is not enough: "the
    # transfer rail" names an event field, so the wording has to be about the
    # amount of a transfer ("the largest transfer", "a transfer of 5000").
    ("transfer", re.compile(r"\b(?:largest|biggest|maximum|highest)\s+transfer\b|"
                            r"\btransfer\s+of\s+\d")),
    ("max_transfer", re.compile(r"\blargest transfer\b|\bbiggest transfer\b")),
]


def _feature_family(p):
    """The candidate feature keywords for a phrase, by its wording."""
    for name, pattern in _FAMILY_TRIGGERS:
        if pattern.search(p):
            fam = _FEATURE_FAMILY.get(name)
            if fam:
                return fam
    return None


# --------------------------------------------------------------------------
# group / list splitting
# --------------------------------------------------------------------------
def _split_group(text, sep=","):
    """Split a said group on commas at the top level (not inside quotes)."""
    return _split_top_level(text)


def _find_group_markers(text):
    """Locate the grouping words in a condition fragment.

    Returns a list of (kind, start, end, payload).
      kind "all"  -> "both ... and ...", "all of these: ..."
      kind "any"  -> "either ... or ...", "any one of these: ..."
    """
    marks = []

    for m in re.finditer(r"\bboth\b", text):
        marks.append(("all", m.start(), m.end(), None))
    for m in re.finditer(r"\ball of these\b", text):
        marks.append(("all", m.start(), m.end(), None))
    for m in re.finditer(r"\beither\b", text):
        marks.append(("any", m.start(), m.end(), None))
    for m in re.finditer(r"\bany one of these\b", text):
        marks.append(("any", m.start(), m.end(), None))
    # "three things: ..." / "two things come together: ..."
    for m in re.finditer(r"\b(?:two|three|four|five)\s+things\b", text):
        marks.append(("all", m.start(), m.end(), None))
    for m in re.finditer(r"\b(?:two|three|four|five)\s+things\b", text):
        marks.append(("any", m.start(), m.end(), None))

    return marks


def _split_on_and_or(text):
    """Split a fragment on ' and ' / ' or ' that join separate conditions.

    Bracketed enumerations are opaque: "outgoing payments (transfers, MFS
    cash-outs, card payments or bill payments)" is one phrase. So is the
    "or" inside an operator phrase: "is missing or null" is one phrase.

    Returns a list of (separator, part) where separator is "and" or "or".
    """
    parts = []
    buf = []
    seps = []
    in_q = False
    depth = 0
    i = 0
    while i < len(text):
        ch = text[i]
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
        if not in_q and depth == 0 and (text[i:i + 5] == " and " or text[i:i + 4] == " or "):
            op = "and" if text[i:i + 5] == " and " else "or"
            nxt = text[i + len(op) + 2:i + len(op) + 22]
            # " or more" / " or less" are boundary phrases, not separators.
            if op == "or" and re.match(r"(more|less)\b", nxt):
                buf.append(ch)
                i += 1
                continue
            # The "or" of "is missing or null" is part of the operator.
            if op == "or" and re.search(r"\bis missing\s*$", "".join(buf), flags=re.I):
                buf.append(ch)
                i += 1
                continue
            parts.append("".join(buf))
            seps.append(op)
            buf = []
            i += len(op) + 2
            continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))

    out = []
    for idx, part in enumerate(parts):
        if not part.strip():
            continue
        sep = seps[idx - 1] if idx > 0 else "and"
        out.append((sep, part))
    return out
