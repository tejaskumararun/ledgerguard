"""Tests for the extended features in db/extended/.

Run:  pytest tests/test_extended.py -v
"""
from datetime import datetime, timedelta

import pytest

from conftest import ROOT, run_sql_file


@pytest.fixture
def trail_bank(bank):
    run_sql_file(ROOT / "db" / "extended" / "money_trail.sql")
    return bank


def test_money_trail_follows_money_through_a_mule(trail_bank):
    bank = trail_bank
    _, victim = bank.customer("Priya", deposit=10000)
    _, mule = bank.customer("Kabir")
    _, other = bank.customer("Rohan", deposit=500)
    since = datetime.now() - timedelta(minutes=1)

    bank.transfer(other, mule, 100)          # before the stolen money: not part of the trail
    bank.transfer(victim, mule, 4000)        # hop 1
    bank.transfer(mule, other, 1000)         # hop 2
    bank.withdraw(mule, 2000)                # hop 2, leaves the system
    bank.transfer(other, victim, 50)         # hop 3 would loop back to the victim: excluded

    rows = bank.call("sp_money_trail", (victim, since, 3))[0]
    trail = [(r["hop"], r["from_name"], r["to_name"], int(r["amount"])) for r in rows]
    assert trail == [
        (1, "Priya", "Kabir", 4000),
        (2, "Kabir", "Rohan", 1000),
        (2, "Kabir", "External bank", 2000),
    ]


def test_money_trail_respects_the_hop_limit(trail_bank):
    bank = trail_bank
    _, a = bank.customer("A", deposit=1000)
    _, b = bank.customer("B")
    _, c = bank.customer("C")
    since = datetime.now() - timedelta(minutes=1)
    bank.transfer(a, b, 500)
    bank.transfer(b, c, 400)
    rows = bank.call("sp_money_trail", (a, since, 1))[0]
    assert [r["to_name"] for r in rows] == ["B"]


def test_money_trail_leaves_out_reversals(trail_bank):
    bank = trail_bank
    maker = bank.add_user("Vikram", role="ANALYST")
    checker = bank.add_user("Sneha", role="ANALYST")
    _, a = bank.customer("A", deposit=1000)
    _, b = bank.customer("B")
    since = datetime.now() - timedelta(minutes=1)
    payment = bank.transfer(a, b, 500)[0]
    bank.decide(bank.request(maker, "REVERSE_TRANSFER", payment), checker)
    rows = bank.call("sp_money_trail", (a, since, 3))[0]
    assert [(r["from_name"], r["to_name"]) for r in rows] == [("A", "B")]


def test_money_trail_leaves_out_payments_on_hold(trail_bank):
    bank = trail_bank
    _, a = bank.customer("A", deposit=10000)
    _, b = bank.customer("B")
    since = datetime.now() - timedelta(minutes=1)
    bank.transfer(a, b, 1000)
    assert bank.withdraw(a, 8500)[1] == "HELD"   # 94% of the Rs 9,000 left: no money moved
    rows = bank.call("sp_money_trail", (a, since, 3))[0]
    assert [(r["from_name"], r["to_name"]) for r in rows] == [("A", "B")]
