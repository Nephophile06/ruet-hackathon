"""Keyword table: event paths, built-in facts, features (Rule Language §1.5, §1.6, §2)."""

MONEY_IN = ("SALARY_CREDIT", "REMITTANCE_IN")
MONEY_OUT = ("TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY")
OUT4 = MONEY_OUT

EVENT_PATHS = {
    "type", "amount", "account_id",
    "customer.id", "customer.segment", "customer.age_band", "customer.account_age_days",
    "customer.last_active_days", "customer.avg_monthly_out", "customer.home_geo",
    "geo", "device_id", "rail", "memo",
    "counterparty.account_id", "counterparty.bank", "counterparty.name", "counterparty.first_seen",
    "agent_id", "card_id", "merchant.id", "merchant.category", "merchant.country",
    "entry_mode", "biller_category", "source", "source_country", "success",
    "old_device_id", "new_device_id", "method",
    "beneficiary.account_id", "beneficiary.bank", "beneficiary.name",
    "ref_seq", "verdict",
}

BUILTINS = {
    "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
}


def getp(obj, path):
    """Dotted path lookup. Missing or null -> None."""
    cur = obj
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


KEYS = {
    "account": "account_id",
    "customer": "customer.id",
    "card": "card_id",
    "device": "device_id",
    "payee": "counterparty.account_id",
}


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


failed = lambda e: e.get("success") is False
succeeded = lambda e: e.get("success") is True
big10k = lambda e: _is_int(e.get("amount")) and e["amount"] >= 10000
small100 = lambda e: _is_int(e.get("amount")) and e["amount"] <= 100
new_payee = lambda e: getp(e, "counterparty.first_seen") is None

FEATURES = {}


def add(name, kind, types, key, window=None, inc=False, filt=None, field=None):
    FEATURES[name] = dict(kind=kind, types=set(types), key=KEYS[key], window=window,
                          inc=inc, filt=filt, field=field)


# kind: count | sum | max | distinct | last | mins_since
add("f.agents_90m", "distinct", ["MFS_CASHOUT"], "account", 90, inc=True, field="agent_id")
add("f.bills_20m", "count", ["BILL_PAY"], "account", 20)
add("f.card_30m", "count", ["CARD_TXN"], "card", 30)
add("f.card_cnt_5m", "count", ["CARD_TXN"], "card", 5)
add("f.card_count_10m", "count", ["CARD_TXN"], "card", 10)
add("f.card_max_120m", "max", ["CARD_TXN"], "card", 120, inc=True)
add("f.card_max_30m", "max", ["CARD_TXN"], "card", 30)
add("f.card_txn_15m", "count", ["CARD_TXN"], "card", 15)
add("f.cash_count_60m", "count", ["MFS_CASHOUT"], "customer", 60)
add("f.cash_max_45m", "max", ["MFS_CASHOUT"], "account", 45)
add("f.cashouts_10m", "count", ["MFS_CASHOUT"], "account", 10)
add("f.cp_senders_30m", "distinct", ["TRANSFER"], "payee", 30, inc=True, field="account_id")
add("f.cust_amt_60m", "sum", ["TRANSFER", "LOGIN"], "customer", 60)
add("f.dev_big_60m", "count", ["TRANSFER", "MFS_CASHOUT"], "device", 60, filt=big10k)
add("f.dev_fail_30m", "count", ["LOGIN"], "device", 30, filt=failed)
add("f.dev_people_60m", "distinct", ["LOGIN", "TRANSFER"], "device", 60, field="customer.id")
add("f.devices_60m", "distinct", ["LOGIN"], "customer", 60, field="device_id")
add("f.failed_25m", "count", ["LOGIN"], "customer", 25, filt=failed)
for n in (20, 30, 45, 60):
    add(f"f.failed_logins_{n}m", "count", ["LOGIN"], "customer", n, filt=failed)
add("f.last_memo", "last", ["TRANSFER"], "account", field="memo")
add("f.last_out_memo", "last", ["TRANSFER", "MFS_CASHOUT"], "account", field="memo")
add("f.last_reset_method", "last", ["PASSWORD_RESET"], "customer", field="method")
add("f.mins_since_device_change", "mins_since", ["DEVICE_CHANGE"], "customer")
add("f.mins_since_fail", "mins_since", ["LOGIN"], "customer", filt=failed)
add("f.mins_since_login", "mins_since", ["LOGIN"], "customer", filt=succeeded)
add("f.mins_since_out", "mins_since", OUT4, "account")
add("f.mins_since_reset", "mins_since", ["PASSWORD_RESET"], "customer")
add("f.mins_since_sim_swap", "mins_since", ["SIM_SWAP"], "customer")
add("f.new_device", "last", ["DEVICE_CHANGE"], "customer", field="new_device_id")
add("f.out_cnt_60m", "count", OUT4, "account", 60)
for n in (10, 15, 20, 25, 30):
    add(f"f.out_count_{n}m", "count", OUT4, "account", n)
add("f.out_new_sum_90m", "sum", ["TRANSFER"], "account", 90, filt=new_payee)
add("f.out_sum_30m_inc", "sum", OUT4, "account", 30, inc=True)
for n in (15, 30, 60, 90):
    add(f"f.out_sum_{n}m", "sum", OUT4, "account", n)
add("f.payers_60m", "distinct", ["TRANSFER"], "payee", 60, field="account_id")
add("f.senders_15m", "distinct", ["TRANSFER"], "payee", 15, inc=True, field="account_id")
add("f.senders_to_cp_60m", "distinct", ["TRANSFER"], "payee", 60, inc=True, field="account_id")
add("f.small_card_10m", "count", ["CARD_TXN"], "card", 10, filt=small100)
add("f.tr_max_60m", "max", ["TRANSFER"], "account", 60)

GRADED = BUILTINS | set(FEATURES)


def _same(a, b):
    return type(a) is type(b) and a == b


def _tagged(v):
    return (type(v).__name__, v)


def compute_feature(name, ev, t, history):
    """history: list of (event, epoch_seconds), earlier events only, in seq order."""
    sp = FEATURES[name]
    kv = getp(ev, sp["key"])
    if kv is None:
        return None
    types, filt, key = sp["types"], sp["filt"], sp["key"]

    def qualifies(e):
        if e["type"] not in types:
            return False
        if not _same(getp(e, key), kv):
            return False
        return filt is None or filt(e)

    cands = [(e, et) for e, et in history if qualifies(e)]
    if sp["window"] is not None:
        lo = t - sp["window"] * 60
        cands = [(e, et) for e, et in cands if lo <= et <= t]
    if sp["inc"] and qualifies(ev):
        cands.append((ev, t))

    k = sp["kind"]
    if k == "count":
        return len(cands)
    if k == "sum":
        return sum(e["amount"] for e, _ in cands if _is_int(e.get("amount")))
    if k == "max":
        vals = [e["amount"] for e, _ in cands if _is_int(e.get("amount"))]
        return max(vals) if vals else None
    if k == "distinct":
        vals = {_tagged(getp(e, sp["field"])) for e, _ in cands if getp(e, sp["field"]) is not None}
        return len(vals)
    if k == "last":
        return getp(cands[-1][0], sp["field"]) if cands else None
    if k == "mins_since":
        return int((t - cands[-1][1]) // 60) if cands else None
    return None
