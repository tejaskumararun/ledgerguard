"""The race demonstration's harness (scripts/race_test.py): the workload, the
safety guard, the thread runner and the measurements. The naive-bank tests use
the scratch database ledgerguard_race; none of them assert that the naive bank
loses money, because that depends on thread timing and would be flaky."""
import threading
from collections import Counter
from decimal import Decimal

import pytest

from scripts import race_test


def test_the_same_seed_gives_the_same_workload():
    first = race_test.make_workload(seed=42, threads=20, per_thread=25)
    second = race_test.make_workload(seed=42, threads=20, per_thread=25)
    assert first == second
    assert race_test.fingerprint(first) == race_test.fingerprint(second)
    assert race_test.fingerprint(race_test.make_workload(43, 20, 25)) != race_test.fingerprint(first)


def test_the_workload_has_the_promised_shape():
    workload = race_test.make_workload(seed=42, threads=20, per_thread=25)
    transfers = [t for batch in workload for t in batch]
    assert len(workload) == 20 and len(transfers) == 500
    assert all(t.sender != t.receiver for t in transfers)
    assert all(0 <= t.sender < 10 and 0 <= t.receiver < 10 for t in transfers)
    assert all(isinstance(t.amount, Decimal) for t in transfers)
    assert all(Decimal("1.00") <= t.amount <= Decimal("400.00") for t in transfers)
    assert all(t.amount == t.amount.quantize(Decimal("0.01")) for t in transfers)


@pytest.mark.parametrize("database", ["ledgerguard", "mysql", "ledgerguard_race2", ""])
def test_the_guard_refuses_any_other_database(database):
    with pytest.raises(SystemExit):
        race_test.guard(database)


@pytest.mark.parametrize("database", ["ledgerguard_race", "ledgerguard_test"])
def test_the_guard_allows_the_scratch_databases(database):
    assert race_test.guard(database) == database


def test_one_batch_split_differently_is_the_same_workload():
    one = race_test.make_workload(seed=42, threads=1, per_thread=500)
    twenty = race_test.make_workload(seed=42, threads=20, per_thread=25)
    assert race_test.fingerprint(one) == race_test.fingerprint(twenty)


# -- the thread runner -------------------------------------------------------------

def test_the_runner_adds_up_every_threads_counts():
    workload = race_test.make_workload(seed=1, threads=5, per_thread=4)

    def worker(transfers, barrier):
        barrier.wait()
        return Counter(accepted=len(transfers))

    counts, _ = race_test.run_threads(worker, workload)
    assert counts["accepted"] == 20


def test_a_failing_thread_fails_the_run_instead_of_hanging():
    workload = race_test.make_workload(seed=1, threads=5, per_thread=1)
    calls = []

    def worker(transfers, barrier):
        calls.append(1)
        if len(calls) == 1:
            raise ConnectionError("database down")       # before the barrier
        barrier.wait()                                    # the others would wait forever
        return Counter()

    with pytest.raises(ConnectionError, match="database down"):
        race_test.run_threads(worker, workload)


# -- measuring ---------------------------------------------------------------------

def test_expected_balances_apply_each_accepted_transfer_once():
    t = race_test.Transfer
    expected = race_test.expected_balances([t(0, 1, Decimal("100.00")), t(1, 2, Decimal("30.50"))])
    assert expected[0] == Decimal("900.00")
    assert expected[1] == Decimal("1069.50")
    assert expected[2] == Decimal("1030.50")
    assert sum(expected.values()) == 10 * race_test.OPENING_BALANCE


def test_the_naive_bank_is_exact_with_one_thread():
    """No concurrency, no race: proves the measurement itself is right."""
    workload = race_test.make_workload(seed=42, threads=1, per_thread=200)
    result = race_test.run_naive(workload, think_ms=0)
    assert result.accepted + result.refused == 200
    assert result.created == 0
    assert result.wrong == 0 and result.negative == 0


def test_the_naive_bank_reports_every_transfer_under_concurrency():
    result = race_test.run_naive(race_test.make_workload(seed=42, threads=8, per_thread=10), 0)
    assert result.accepted + result.refused == 80
    assert result.total_before == 10 * race_test.OPENING_BALANCE


# -- LedgerGuard (loads db/schema.sql into ledgerguard_test) ---------------------------

def test_ledgerguard_keeps_the_books_exact_under_concurrency():
    """Unlike the naive bank, this one may be asserted: the locks make it exact."""
    result = race_test.run_ledgerguard(race_test.make_workload(seed=42, threads=10, per_thread=10))
    assert result.accepted + result.refused == 100
    assert result.accepted > 0
    assert result.created == 0
    assert result.wrong == 0 and result.negative == 0
    assert result.deadlocks == 0
    assert result.checks == "4/4 PASS"


# -- the report ----------------------------------------------------------------------

def fake_result(version, think_ms, created, wrong=0):
    before = 10 * race_test.OPENING_BALANCE
    return race_test.RunResult(version, think_ms, accepted=90, refused=10, deadlocks=0,
                               total_before=before, total_after=before + Decimal(created),
                               negative=0, wrong=wrong, seconds=0.5,
                               checks="4/4 PASS" if think_ms is None else "-")


def test_the_summary_gives_median_and_range_per_setting():
    results = [fake_result("Naive", 0, "100.00", 10), fake_result("Naive", 0, "900.00", 10),
               fake_result("Naive", 0, "300.00", 9), fake_result("LedgerGuard", None, "0.00")]
    lines = race_test.summary(results)
    assert lines[0].startswith("Naive, 0 ms think: 3 run(s), created/lost median ₹300.00 "
                               "(range ₹100.00 to ₹900.00)")
    assert lines[1].startswith("LedgerGuard: 1 run(s), created/lost median ₹0.00")
    assert lines[1].endswith("ledger check 4/4 PASS")


def test_main_saves_the_chart_and_the_table(tmp_path):
    chart, table = tmp_path / "race.png", tmp_path / "race.md"
    results = race_test.main(["--threads", "4", "--per-thread", "5", "--think-ms", "0",
                              "--chart", str(chart), "--table", str(table)])
    assert [r.version for r in results] == ["Naive", "LedgerGuard"]
    assert chart.read_bytes()[:8] == b"\x89PNG\r\n\x1a\n"
    text = table.read_text(encoding="utf-8")
    assert "| LedgerGuard | - |" in text and "4/4 PASS" in text
    assert "## Summary" in text
