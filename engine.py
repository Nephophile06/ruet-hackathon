"""One night = one Session: ordering, ledger, rules, pipeline (Problem Statement §6, §10)."""
import asyncio
import json
import logging
import unicodedata
from collections import defaultdict
from datetime import date, datetime

import compiler
from features import (BUILTINS, EVENT_PATHS, FEATURES, GRADED, MONEY_IN, MONEY_OUT,
                      compute_feature, getp)

log = logging.getLogger("engine")

ACK = {"decision": "ACK", "reason_codes": ["NONE"], "matched_rules": [], "actions": []}
SEVERITY = {"APPROVE": 0, "HOLD": 1, "DECLINE": 2}


def epoch(ts):
    return datetime.fromisoformat(ts).timestamp()


def payload_key(ev):
    return json.dumps({k: v for k, v in ev.items() if k != "received_at"}, sort_keys=True, ensure_ascii=False)


# ---------------- condition evaluation (Rule Language §1.3, §1.4) ----------------
def _kind(v):
    if v is None:
        return None
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float)):
        return "num"
    if isinstance(v, str):
        return "str"
    return type(v).__name__


def _eq(a, b):
    return _kind(a) is not None and _kind(a) == _kind(b) and a == b


def _norm(s):
    return unicodedata.normalize("NFC", s).lower()


def leaf(op, fv, v):
    if op == "is_missing":
        return fv is None
    if fv is None:
        return False
    if op in ("eq", "neq"):
        if _kind(fv) != _kind(v):
            return False
        return fv == v if op == "eq" else fv != v
    if op in ("gt", "gte", "lt", "lte"):
        if _kind(fv) != "num" or _kind(v) != "num":
            return False
        return {"gt": fv > v, "gte": fv >= v, "lt": fv < v, "lte": fv <= v}[op]
    if op in ("in", "not_in"):
        if not isinstance(v, list):
            return False
        hit = any(_eq(fv, e) for e in v)
        return hit if op == "in" else not hit
    if op == "contains_any":
        if not isinstance(fv, str) or not isinstance(v, list):
            return False
        f = _norm(fv)
        return any(isinstance(e, str) and _norm(e) in f for e in v)
    return False


def eval_cond(c, get):
    if "all" in c:
        return all(eval_cond(x, get) for x in c["all"])
    if "any" in c:
        return any(eval_cond(x, get) for x in c["any"])
    if "not" in c:
        return not eval_cond(c["not"], get)
    return leaf(c.get("op"), get(c.get("fact")), c.get("value"))


def facts_of(c, acc):
    if "all" in c or "any" in c:
        for x in c.get("all", c.get("any", [])):
            facts_of(x, acc)
    elif "not" in c:
        facts_of(c["not"], acc)
    elif isinstance(c.get("fact"), str):
        acc.append(c["fact"])
    return acc


# ---------------- session ----------------
class Session:
    def __init__(self, sid, config):
        self.sid = sid
        self.lock = asyncio.Lock()
        self.next = 1
        self.stored = {}          # seq -> (key, status, body)
        self.pending = {}         # seq -> (key, event, future)
        self.timer = None
        self.timer_target = None
        self.gap_s = config["gap_timeout_ms"] / 1000.0
        self.cap = config["hold_capacity_per_hour"]
        self.bal = {a["account_id"]: a["balance"] for a in config["accounts"]}
        self.frozen = set()
        self.holds = {}           # seq -> dict(account, amount, receiver, open)
        self.hour_holds = defaultdict(int)
        self.history = []         # (event, epoch) processed, in seq order
        self.events = {}          # seq -> processed event
        self.fraud_payees = set()
        self.rules = []
        self.default = {"decision": "APPROVE", "reason": "NONE"}
        self.fact_names = []

    # ---------- ordering ----------
    async def submit(self, ev):
        seq, key = ev["seq"], payload_key(ev)
        async with self.lock:
            if seq in self.stored:
                k, st, body = self.stored[seq]
                if k != key:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
                return st, body
            if seq in self.pending:
                k, _, fut = self.pending[seq]
                if k != key:
                    return 409, {"error": "PAYLOAD_MISMATCH"}
            elif seq < self.next:
                return 409, {"error": "STALE_SEQ"}
            else:
                fut = asyncio.get_running_loop().create_future()
                self.pending[seq] = (key, ev, fut)
                await self._drain()
                self._arm_timer()
        return await asyncio.shield(fut)

    async def _drain(self):
        while self.next in self.pending:
            key, ev, fut = self.pending.pop(self.next)
            try:
                st, body = await self.process(ev)
            except Exception:
                log.exception("process failed seq=%s", ev.get("seq"))
                st, body = 500, {"error": "INTERNAL"}
            self.stored[self.next] = (key, st, body)
            if not fut.done():
                fut.set_result((st, body))
            self.next += 1

    def _arm_timer(self):
        if self.pending and self.next not in self.pending:
            if self.timer_target != self.next:
                if self.timer:
                    self.timer.cancel()
                self.timer_target = self.next
                self.timer = asyncio.create_task(self._gap(self.next))
        else:
            if self.timer:
                self.timer.cancel()
            self.timer, self.timer_target = None, None

    async def _gap(self, target):
        try:
            await asyncio.sleep(self.gap_s)
        except asyncio.CancelledError:
            return
        async with self.lock:
            if self.next != target or not self.pending or self.next in self.pending:
                return
            lo = min(self.pending)
            while self.next < lo:          # give up the missing slot(s)
                log.info("%s: giving up seq %s", self.sid, self.next)
                self.next += 1
            self.timer, self.timer_target = None, None
            await self._drain()
            self._arm_timer()

    # ---------- rules ----------
    async def load_rules(self, ruleset, initial):
        compiled = await compiler.compile_ruleset(ruleset)
        if compiled is None:
            if initial:
                self.default = ruleset.get("default", self.default)
                self.rules, self.fact_names = [], []
            return False
        self.default = ruleset["default"]
        self.rules = compiled
        names = []
        for r in compiled:
            for f in facts_of(r["when"], []):
                if (f in GRADED or f.startswith(compiler.UNDEFINED_FACT_PREFIX)) \
                        and f not in names:
                    names.append(f)
        self.fact_names = names
        return True

    # ---------- facts ----------
    def make_getter(self, ev, t):
        cache = {}
        cust = ev.get("customer") or {}

        def builtin(name):
            typ = ev["type"]
            if name == "account.balance":
                return self.bal.get(ev.get("account_id"))
            if name == "txn.hour":
                return int(ev["ts"][11:13])
            if name == "txn.geo_is_home":
                return None if ev.get("geo") is None else ev["geo"] == cust.get("home_geo")
            if name == "txn.amount_pct_of_monthly_avg":
                return ev["amount"] * 100 // max(1, cust.get("avg_monthly_out") or 0)
            if typ != "TRANSFER":
                return None
            cp = ev.get("counterparty") or {}
            if name == "counterparty.is_new":
                return cp.get("first_seen") is None
            if name == "counterparty.first_seen_days":
                if cp.get("first_seen") is None:
                    return None
                return (date.fromisoformat(ev["ts"][:10]) - date.fromisoformat(cp["first_seen"])).days
            if name == "counterparty.confirmed_fraud":
                return cp.get("account_id") in self.fraud_payees
            if name == "counterparty.mins_since_beneficiary_add":
                last = None
                for e, et in self.history:
                    if (e["type"] == "BENEFICIARY_ADD" and getp(e, "customer.id") == cust.get("id")
                            and getp(e, "beneficiary.account_id") == cp.get("account_id")):
                        last = et
                return None if last is None else int((t - last) // 60)
            return None

        def get(name):
            if name in cache:
                return cache[name]
            v = None
            if isinstance(name, str):
                if name.startswith("event."):
                    p = name[6:]
                    v = getp(ev, p) if p in EVENT_PATHS else None
                elif name in BUILTINS:
                    v = builtin(name)
                elif name in FEATURES:
                    v = compute_feature(name, ev, t, self.history)
            cache[name] = v
            return v

        return get

    # ---------- the pipeline ----------
    async def process(self, ev):
        typ = ev["type"]
        if typ == "SESSION_START":
            ok = await self.load_rules(ev["config"]["rules"], initial=True)
            return (200, dict(ACK)) if ok else (422, {"error": "COMPILATION_FAILED"})
        if typ == "RULES_UPDATE":
            ok = await self.load_rules(ev["rules"], initial=False)
            return (200, dict(ACK)) if ok else (422, {"error": "COMPILATION_FAILED"})

        t = epoch(ev["ts"])
        try:
            if typ in MONEY_IN:
                return 200, self._money_in(ev)
            if typ in MONEY_OUT:
                return 200, self._money_out(ev, t)
            if typ == "ANALYST_VERDICT":
                self._verdict(ev)
            return 200, dict(ACK)
        finally:
            self.history.append((ev, t))
            self.events[ev["seq"]] = ev

    def _money_in(self, ev):
        acc = ev["account_id"]
        self.bal[acc] += ev["amount"]
        return {"decision": "APPROVE", "reason_codes": ["NONE"], "matched_rules": [], "actions": [],
                "balance_after": self.bal[acc], "facts": {},
                "explanation": f"Incoming {ev['type']} of {ev['amount']} Taka credited; money in is always approved."}

    def _simple(self, acc, decision, code, why):
        return {"decision": decision, "reason_codes": [code], "matched_rules": [], "actions": [],
                "balance_after": self.bal[acc], "facts": {}, "explanation": why}

    def _money_out(self, ev, t):
        acc, amt = ev["account_id"], ev["amount"]
        if acc in self.frozen:
            return self._simple(acc, "DECLINE", "ACCOUNT_FROZEN", "Source account is frozen.")
        if self.bal[acc] < amt:
            return self._simple(acc, "DECLINE", "INSUFFICIENT_FUNDS",
                                f"Available balance {self.bal[acc]} is lower than {amt}.")

        get = self.make_getter(ev, t)
        facts = {n: get(n) for n in self.fact_names}

        matched = []
        for r in self.rules:
            if eval_cond(r["when"], get):
                matched.append(r)
                if r["stop"]:
                    break

        if matched:
            decision = max((r["then"]["decision"] for r in matched), key=SEVERITY.get)
            reasons = []
            for r in matched:
                if r["then"]["reason"] not in reasons:
                    reasons.append(r["then"]["reason"])
            if len(reasons) > 1 and "NONE" in reasons:
                reasons.remove("NONE")
        else:
            decision = self.default["decision"]
            reasons = [self.default["reason"]]
        matched_ids = [r["id"] for r in matched]

        # step 5: hold capacity (by Dhaka hour of the event)
        if decision == "HOLD":
            hour = ev["ts"][:13]
            if self.hour_holds[hour] >= self.cap:
                decision, reasons = "APPROVE", ["HOLD_CAPACITY_EXCEEDED"]
            else:
                self.hour_holds[hour] += 1

        # step 6: freeze
        actions = []
        if decision == "DECLINE" and any(r["then"]["decision"] == "DECLINE" and r["then"].get("freeze")
                                         for r in matched):
            actions = [{"type": "FREEZE", "account_id": acc}]
            self.frozen.add(acc)

        # step 7: money effect
        receiver = None
        if ev["type"] == "TRANSFER" and ev.get("rail") == "INTERNAL":
            receiver = getp(ev, "counterparty.account_id")
        if decision == "APPROVE":
            self.bal[acc] -= amt
            if receiver in self.bal:
                self.bal[receiver] += amt
        elif decision == "HOLD":
            self.bal[acc] -= amt
            self.holds[ev["seq"]] = {"account": acc, "amount": amt, "receiver": receiver, "open": True}

        why = (f"{decision}: matched {matched_ids or 'no rule'} -> {reasons}. "
               f"Facts: {json.dumps(facts, ensure_ascii=False)}")
        return {"decision": decision, "reason_codes": reasons, "matched_rules": matched_ids,
                "actions": actions, "balance_after": self.bal[acc], "facts": facts, "explanation": why}

    def _verdict(self, ev):
        ref, verdict = ev["ref_seq"], ev["verdict"]
        h = self.holds.get(ref)
        if h and h["open"]:
            h["open"] = False
            if verdict == "FRAUD":
                self.bal[h["account"]] += h["amount"]
            elif h["receiver"] in self.bal:
                self.bal[h["receiver"]] += h["amount"]
        tgt = self.events.get(ref)
        if verdict == "FRAUD" and tgt and tgt["type"] == "TRANSFER":
            p = getp(tgt, "counterparty.account_id")
            if p is not None:
                self.fraud_payees.add(p)
