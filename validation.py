"""Request validation for Night Watch (Problem Statement §7, §8.4)."""
from datetime import datetime
import re

from features import MONEY_IN, MONEY_OUT

VALID_TYPES = {
    "SESSION_START", "SESSION_END", "RULES_UPDATE", "ANALYST_VERDICT",
    "BENEFICIARY_ADD", "BILL_PAY", "CARD_TXN", "DEVICE_CHANGE",
    "LOGIN", "MFS_CASHOUT", "PASSWORD_RESET", "REMITTANCE_IN",
    "SALARY_CREDIT", "SIM_SWAP", "TRANSFER",
}

VALID_RAILS = {"NPSB", "BEFTN", "RTGS", "INTERNAL"}
VALID_ENTRY_MODES = {"ONLINE", "POS"}
VALID_VERDICTS = {"FRAUD", "LEGIT"}
VALID_SEGMENTS = {"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"}
VALID_AGE_BANDS = {"18-25", "26-35", "36-45", "46-59", "60+"}
VALID_DECISIONS = {"APPROVE", "HOLD", "DECLINE"}
VALID_REASONS = {
    "ACCOUNT_TAKEOVER", "MULE_ACTIVITY", "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING", "DORMANT_REACTIVATION", "NONE",
}

TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _is_int(v):
    return isinstance(v, int) and not isinstance(v, bool)


def _is_str(v):
    return isinstance(v, str) and len(v) > 0


def _valid_ts(v):
    if not isinstance(v, str) or not TS_RE.match(v):
        return False
    try:
        datetime.fromisoformat(v)
        return True
    except ValueError:
        return False


def _valid_date(v):
    if not isinstance(v, str) or not DATE_RE.match(v):
        return False
    try:
        datetime.strptime(v, "%Y-%m-%d")
        return True
    except ValueError:
        return False


def _req(obj, keys):
    for k in keys:
        if k not in obj or obj[k] is None:
            return k
    return None


def _validate_customer(c):
    if not isinstance(c, dict):
        return (400, {"error": "INVALID_FIELD"})
    miss = _req(c, [
        "id", "segment", "age_band", "account_age_days",
        "last_active_days", "avg_monthly_out", "home_geo",
    ])
    if miss:
        return (400, {"error": "MISSING_FIELD"})
    if not _is_str(c["id"]) or not _is_str(c["home_geo"]):
        return (400, {"error": "INVALID_FIELD"})
    if c["segment"] not in VALID_SEGMENTS or c["age_band"] not in VALID_AGE_BANDS:
        return (400, {"error": "INVALID_FIELD"})
    if not (_is_int(c["account_age_days"]) and c["account_age_days"] >= 0):
        return (400, {"error": "INVALID_FIELD"})
    if not (_is_int(c["last_active_days"]) and c["last_active_days"] >= 0):
        return (400, {"error": "INVALID_FIELD"})
    if not (_is_int(c["avg_monthly_out"]) and c["avg_monthly_out"] >= 0):
        return (400, {"error": "INVALID_FIELD"})
    return None


def _validate_ruleset(rs):
    if not isinstance(rs, dict):
        return (400, {"error": "INVALID_FIELD"})
    miss = _req(rs, ["version", "default", "rules"])
    if miss:
        return (400, {"error": "MISSING_FIELD"})
    if (
        not _is_str(rs["version"])
        or not isinstance(rs["default"], dict)
        or not isinstance(rs["rules"], list)
    ):
        return (400, {"error": "INVALID_FIELD"})
    d = rs["default"]
    if _req(d, ["decision", "reason"]):
        return (400, {"error": "MISSING_FIELD"})
    if d["decision"] not in VALID_DECISIONS or d["reason"] not in VALID_REASONS:
        return (400, {"error": "INVALID_FIELD"})
    for r in rs["rules"]:
        if not isinstance(r, dict):
            return (400, {"error": "INVALID_FIELD"})
        if _req(r, ["id", "priority", "enabled", "text"]):
            return (400, {"error": "MISSING_FIELD"})
        if (
            not _is_str(r["id"])
            or not _is_int(r["priority"])
            or not isinstance(r["enabled"], bool)
            or not isinstance(r["text"], str)
        ):
            return (400, {"error": "INVALID_FIELD"})
    return None


def validate_event(ev, sessions):
    """Returns None if valid, else (http_status, error_body)."""
    if not isinstance(ev, dict):
        return (400, {"error": "MALFORMED_JSON"})

    miss = _req(ev, ["session_id", "seq", "type", "ts", "received_at"])
    if miss:
        return (400, {"error": "MISSING_FIELD"})

    if not _is_str(ev["session_id"]) or not (_is_int(ev["seq"]) and ev["seq"] >= 1):
        return (400, {"error": "INVALID_FIELD"})
    if not _valid_ts(ev["ts"]) or not _valid_ts(ev["received_at"]):
        return (400, {"error": "INVALID_FIELD"})

    typ = ev["type"]
    if not isinstance(typ, str) or typ not in VALID_TYPES:
        return (400, {"error": "UNKNOWN_TYPE"})

    sid = ev["session_id"]
    if typ != "SESSION_START" and sid not in sessions:
        return (400, {"error": "UNKNOWN_SESSION"})

    if typ == "SESSION_START":
        if ev["seq"] != 1:
            return (400, {"error": "INVALID_FIELD"})
        if _req(ev, ["config"]):
            return (400, {"error": "MISSING_FIELD"})
        cfg = ev["config"]
        if not isinstance(cfg, dict):
            return (400, {"error": "INVALID_FIELD"})
        if _req(cfg, [
            "night_start", "night_end", "hold_capacity_per_hour",
            "gap_timeout_ms", "accounts", "rules",
        ]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_valid_ts(cfg["night_start"]) and _valid_ts(cfg["night_end"])):
            return (400, {"error": "INVALID_FIELD"})
        if not (_is_int(cfg["hold_capacity_per_hour"]) and cfg["hold_capacity_per_hour"] >= 0):
            return (400, {"error": "INVALID_FIELD"})
        if not (_is_int(cfg["gap_timeout_ms"]) and cfg["gap_timeout_ms"] > 0):
            return (400, {"error": "INVALID_FIELD"})
        if not isinstance(cfg["accounts"], list) or len(cfg["accounts"]) == 0:
            return (400, {"error": "INVALID_FIELD"})
        for a in cfg["accounts"]:
            if not isinstance(a, dict) or _req(a, ["account_id", "customer_id", "balance"]):
                return (400, {"error": "MISSING_FIELD"})
            if not (
                _is_str(a["account_id"])
                and _is_str(a["customer_id"])
                and _is_int(a["balance"])
                and a["balance"] >= 0
            ):
                return (400, {"error": "INVALID_FIELD"})
        return _validate_ruleset(cfg["rules"])

    if typ == "SESSION_END":
        return None

    if typ == "RULES_UPDATE":
        if _req(ev, ["rules"]):
            return (400, {"error": "MISSING_FIELD"})
        return _validate_ruleset(ev["rules"])

    if typ == "ANALYST_VERDICT":
        if _req(ev, ["ref_seq", "verdict"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_int(ev["ref_seq"]) and ev["ref_seq"] >= 1) or ev["verdict"] not in VALID_VERDICTS:
            return (400, {"error": "INVALID_FIELD"})
        return None

    if _req(ev, ["customer"]):
        return (400, {"error": "MISSING_FIELD"})
    cerr = _validate_customer(ev["customer"])
    if cerr:
        return cerr

    if typ == "SIM_SWAP":
        return None

    if typ == "LOGIN":
        if _req(ev, ["device_id", "geo", "success"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(ev["device_id"]) and _is_str(ev["geo"]) and isinstance(ev["success"], bool)):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "DEVICE_CHANGE":
        if _req(ev, ["old_device_id", "new_device_id"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(ev["old_device_id"]) and _is_str(ev["new_device_id"])):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "PASSWORD_RESET":
        if _req(ev, ["device_id", "method"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(ev["device_id"]) and _is_str(ev["method"])):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "BENEFICIARY_ADD":
        if _req(ev, ["beneficiary"]):
            return (400, {"error": "MISSING_FIELD"})
        b = ev["beneficiary"]
        if not isinstance(b, dict):
            return (400, {"error": "INVALID_FIELD"})
        if _req(b, ["account_id", "bank", "name"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(b["account_id"]) and _is_str(b["bank"]) and _is_str(b["name"])):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ in MONEY_IN or typ in MONEY_OUT:
        if _req(ev, ["account_id", "amount"]):
            return (400, {"error": "MISSING_FIELD"})
        if not _is_str(ev["account_id"]) or not (_is_int(ev["amount"]) and ev["amount"] > 0):
            return (400, {"error": "INVALID_FIELD"})
        sess = sessions[sid]
        if ev["account_id"] not in sess.bal:
            return (400, {"error": "UNKNOWN_ACCOUNT"})

    if typ == "SALARY_CREDIT":
        if _req(ev, ["source"]):
            return (400, {"error": "MISSING_FIELD"})
        if not _is_str(ev["source"]):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "REMITTANCE_IN":
        if _req(ev, ["source_country"]):
            return (400, {"error": "MISSING_FIELD"})
        if not _is_str(ev["source_country"]):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "BILL_PAY":
        if _req(ev, ["biller_category"]):
            return (400, {"error": "MISSING_FIELD"})
        if not _is_str(ev["biller_category"]):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "MFS_CASHOUT":
        if _req(ev, ["agent_id", "geo"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(ev["agent_id"]) and _is_str(ev["geo"])):
            return (400, {"error": "INVALID_FIELD"})
        if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "CARD_TXN":
        if _req(ev, ["card_id", "merchant", "entry_mode"]):
            return (400, {"error": "MISSING_FIELD"})
        if not _is_str(ev["card_id"]) or ev["entry_mode"] not in VALID_ENTRY_MODES:
            return (400, {"error": "INVALID_FIELD"})
        m = ev["merchant"]
        if not isinstance(m, dict):
            return (400, {"error": "INVALID_FIELD"})
        if _req(m, ["id", "category", "country"]):
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(m["id"]) and _is_str(m["category"]) and _is_str(m["country"])):
            return (400, {"error": "INVALID_FIELD"})
        return None

    if typ == "TRANSFER":
        if _req(ev, ["rail", "device_id", "geo", "counterparty"]):
            return (400, {"error": "MISSING_FIELD"})
        if ev["rail"] not in VALID_RAILS or not (_is_str(ev["device_id"]) and _is_str(ev["geo"])):
            return (400, {"error": "INVALID_FIELD"})
        if "memo" in ev and ev["memo"] is not None and not isinstance(ev["memo"], str):
            return (400, {"error": "INVALID_FIELD"})
        cp = ev["counterparty"]
        if not isinstance(cp, dict):
            return (400, {"error": "INVALID_FIELD"})
        for k in ("account_id", "bank", "name", "first_seen"):
            if k not in cp:
                return (400, {"error": "MISSING_FIELD"})
        if cp["account_id"] is None or cp["bank"] is None or cp["name"] is None:
            return (400, {"error": "MISSING_FIELD"})
        if not (_is_str(cp["account_id"]) and _is_str(cp["bank"]) and _is_str(cp["name"])):
            return (400, {"error": "INVALID_FIELD"})
        if cp["first_seen"] is not None and not _valid_date(cp["first_seen"]):
            return (400, {"error": "INVALID_FIELD"})
        if ev["rail"] == "INTERNAL" and cp["account_id"] not in sessions[sid].bal:
            return (400, {"error": "UNKNOWN_ACCOUNT"})
        return None

    return None
