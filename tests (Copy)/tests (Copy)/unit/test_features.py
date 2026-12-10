"""Unit tests for the keyword-table fact and feature computations."""

from __future__ import annotations

from nightwatch.engine import Account
from nightwatch.features import MISSING, compute_fact, contains_any
from tests import support as s


class FakeSession:
    def __init__(self, balance=100000, history=None):
        self.accounts = {s.DEFAULT_ACCOUNT: Account(s.DEFAULT_ACCOUNT, s.DEFAULT_CUSTOMER, balance)}
        self.history = list(history or [])
        self.confirmed_fraud = set()


def fact(session, event, name):
    return compute_fact(session, event, name)


def test_event_field_and_null_are_missing():
    event = s.transfer(2, 500, memo="hello")
    assert fact(FakeSession(), event, "event.amount") == 500
    assert fact(FakeSession(), event, "event.memo") == "hello"
    assert fact(FakeSession(), event, "event.agent_id") is MISSING
    event["memo"] = None
    assert fact(FakeSession(), event, "event.memo") is MISSING


def test_account_balance_is_available_after_holds():
    session = FakeSession(balance=100000)
    account = session.accounts[s.DEFAULT_ACCOUNT]
    account.open_holds[1] = 15000
    event = s.transfer(2, 1000)
    assert fact(session, event, "account.balance") == 85000


def test_account_balance_missing_for_non_money_out():
    assert fact(FakeSession(), s.login(2), "account.balance") is MISSING


def test_txn_hour_and_geo_is_home():
    session = FakeSession()
    event = s.transfer(2, 1000, geo="Dhaka", hour=23)
    assert fact(session, event, "txn.hour") == 23
    assert fact(session, event, "txn.geo_is_home") is True
    event["geo"] = "Chattogram"
    assert fact(session, event, "txn.geo_is_home") is False


def test_amount_pct_of_monthly_average_floor():
    session = FakeSession()
    event = s.transfer(2, 30000)
    # 30000 * 100 // 20000
    assert fact(session, event, "txn.amount_pct_of_monthly_avg") == 150


def test_counterparty_is_new_and_first_seen_days():
    session = FakeSession()
    new_payee = s.transfer(2, 1000)
    assert fact(session, new_payee, "counterparty.is_new") is True
    assert fact(session, new_payee, "counterparty.first_seen_days") is MISSING

    old = s.transfer(
        3,
        1000,
        counterparty={"account_id": "X-1", "bank": "B", "name": "P", "first_seen": "2026-12-01"},
    )
    assert fact(session, old, "counterparty.is_new") is False
    assert fact(session, old, "counterparty.first_seen_days") == 9


def test_confirmed_fraud_is_payee_scoped():
    session = FakeSession()
    session.confirmed_fraud.add("X-1")
    event = s.transfer(2, 1000)
    assert fact(session, event, "counterparty.confirmed_fraud") is True
    event["counterparty"]["account_id"] = "X-2"
    assert fact(session, event, "counterparty.confirmed_fraud") is False


def test_out_count_window_excludes_current():
    prior = s.transfer(2, 1000, minute=1)
    session = FakeSession(history=[prior])
    current = s.transfer(3, 1000, minute=10)
    assert fact(session, current, "f.out_count_10m") == 1
    assert fact(session, current, "f.out_count_15m") == 1


def test_out_count_window_boundary_inclusive():
    prior = s.transfer(2, 1000, minute=0)
    session = FakeSession(history=[prior])
    boundary = s.transfer(3, 1000, minute=10)
    assert fact(session, boundary, "f.out_count_10m") == 1
    later = s.transfer(4, 1000, minute=11)
    assert fact(session, later, "f.out_count_10m") == 0


def test_out_sum_and_include_current():
    prior = s.transfer(2, 1000, minute=1)
    session = FakeSession(history=[prior])
    current = s.transfer(3, 500, minute=5)
    assert fact(session, current, "f.out_sum_30m") == 1000
    assert fact(session, current, "f.out_sum_30m_inc") == 1500


def test_out_new_sum_90m_counts_missing_first_seen_key():
    # A transfer whose counterparty block omits first_seen entirely still counts
    # as a new payee for f.out_new_sum_90m.
    prior = s.transfer(2, 1000, minute=1)
    del prior["counterparty"]["first_seen"]
    old = s.transfer(
        3,
        500,
        minute=2,
        counterparty={"account_id": "X-2", "bank": "B", "name": "P", "first_seen": "2026-01-01"},
    )
    session = FakeSession(history=[prior, old])
    current = s.transfer(4, 100, minute=3)
    assert fact(session, current, "f.out_new_sum_90m") == 1000


def test_mins_since_sim_swap_uses_latest_earlier_event():
    swap = s.sim_swap(2, minute=0)
    session = FakeSession(history=[swap])
    current = s.transfer(3, 1000, minute=15)
    assert fact(session, current, "f.mins_since_sim_swap") == 15
    no_history = FakeSession()
    assert fact(no_history, current, "f.mins_since_sim_swap") is MISSING


def test_failed_login_count_feature():
    fails = [s.login(i, success=False, minute=i) for i in range(2, 4)]
    session = FakeSession(history=fails)
    current = s.transfer(10, 1000, minute=5)
    assert fact(session, current, "f.failed_logins_45m") == 2
    assert fact(session, current, "f.failed_25m") == 2


def test_devices_60m_counts_distinct_devices_for_customer():
    history = [
        s.login(2, device_id="D-1", minute=1),
        s.login(3, device_id="D-2", minute=2),
        s.login(4, device_id="D-1", minute=3),
    ]
    session = FakeSession(history=history)
    current = s.transfer(5, 1000, minute=4)
    assert fact(session, current, "f.devices_60m") == 2


def test_feature_is_missing_when_current_event_lacks_key():
    session = FakeSession()
    event = s.envelope(2, "SIM_SWAP", customer=s.customer())
    assert fact(session, event, "f.out_count_10m") is MISSING


def test_senders_to_payee_features():
    history = [
        s.transfer(2, 100, minute=1),
        s.transfer(3, 100, minute=2, account_id="A-2", cust=s.customer(id="C-2")),
    ]
    session = FakeSession(history=history)
    current = s.transfer(4, 100, minute=3, account_id="A-3", cust=s.customer(id="C-3"))
    assert fact(session, current, "f.payers_60m") == 2
    assert fact(session, current, "f.senders_to_cp_60m") == 3


def test_contains_any_normalizes_case_and_unicode():
    assert contains_any("Invest BONUS now", ["bonus"]) is True
    assert contains_any("caf\u00e9", ["CAF\u00c9"]) is True
    assert contains_any("hello", []) is False
    assert contains_any(None, ["x"]) is False
