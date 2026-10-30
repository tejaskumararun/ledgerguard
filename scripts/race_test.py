"""Race demonstration (docs/SPEC.md section 5): the same concurrent transfers
run against a naive bank and through sp_transfer.

    python scripts/race_test.py                       # 20 threads x 25, seed 42, think 0 and 5 ms
    python scripts/race_test.py --runs 5 --think-ms 0 5 10

Only scratch databases are used: ledgerguard_race for the naive bank, and
ledgerguard_test (reloaded from db/schema.sql) for LedgerGuard. The demo
database ledgerguard is never touched. Connection settings are the test
suite's, LG_TEST_DB_HOST, _PORT, _USER (root) and _PASSWORD, from the
environment or .env. The mysql client must be on PATH (for schema.sql).
"""
import argparse
import hashlib
import os
import random
import re
import subprocess
import sys
import threading
import time
import uuid
from collections import Counter
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import NamedTuple

import mysql.connector
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "db" / "schema.sql"
load_dotenv(ROOT / ".env")
sys.path.insert(0, str(ROOT))       # run as a script, so the app package isn't on the path

from app.formatting import inr      # noqa: E402  ₹ with Indian grouping, like the app

NAIVE_DB = "ledgerguard_race"
LEDGER_DB = os.getenv("LG_TEST_DB_NAME", "ledgerguard_test")
# The script drops and recreates databases: it may touch these two and no other
SCRATCH_DATABASES = {"ledgerguard_race", "ledgerguard_test"}

WALLETS = 10
OPENING_BALANCE = Decimal("1000.00")
MIN_PAISE, MAX_PAISE = 100, 40_000          # ₹1.00 to ₹400.00


# -- connections -----------------------------------------------------------------

def guard(database: str) -> str:
    """Refuse any database but the two scratch ones, before connecting."""
    if database not in SCRATCH_DATABASES:
        sys.exit(f"Refusing to use database {database!r}: race_test.py only touches "
                 f"{sorted(SCRATCH_DATABASES)}.")
    return database


def server_config() -> dict:
    return {
        "host": os.getenv("LG_TEST_DB_HOST", os.getenv("LG_DB_HOST", "127.0.0.1")),
        "port": int(os.getenv("LG_TEST_DB_PORT", os.getenv("LG_DB_PORT", "3306"))),
        "user": os.getenv("LG_TEST_DB_USER", "root"),
        "password": os.getenv("LG_TEST_DB_PASSWORD", ""),
    }


def connect(database: str | None = None):
    """A new autocommit connection. Each thread opens its own: one connection
    is one session and runs one statement at a time, so a shared connection
    would quietly turn the race into a queue."""
    config = server_config()
    if database is not None:
        config["database"] = guard(database)
    return mysql.connector.connect(autocommit=True, **config)


def load_schema(database: str) -> None:
    """Load db/schema.sql into `database` instead of ledgerguard. The file uses
    DELIMITER, so it goes through the mysql client, as in tests/conftest.py."""
    guard(database)
    text = SCHEMA.read_text(encoding="utf-8")
    text = re.sub(r"\b(DROP DATABASE IF EXISTS|CREATE DATABASE|USE)\s+ledgerguard\b",
                  rf"\1 {database}", text)
    config = server_config()
    command = ["mysql", f"--host={config['host']}", f"--port={config['port']}",
               f"--user={config['user']}", "--default-character-set=utf8mb4"]
    subprocess.run(command, input=text.encode("utf-8"), check=True, capture_output=True,
                   env=dict(os.environ, MYSQL_PWD=config["password"]))


# -- the workload ----------------------------------------------------------------

class Transfer(NamedTuple):
    sender: int                     # wallet index 0..WALLETS-1, mapped to ids by each version
    receiver: int
    amount: Decimal


def make_workload(seed: int, threads: int, per_thread: int) -> list[list[Transfer]]:
    """Every thread's transfers, made before any thread starts, so both
    versions run exactly the same list. Random pairs of different wallets,
    ₹1.00 to ₹400.00 in whole paise, as Decimal (never float)."""
    rng = random.Random(seed)
    workload = []
    for _ in range(threads):
        transfers = []
        for _ in range(per_thread):
            sender, receiver = rng.sample(range(WALLETS), 2)
            paise = rng.randint(MIN_PAISE, MAX_PAISE)
            transfers.append(Transfer(sender, receiver, Decimal(paise).scaleb(-2)))
        workload.append(transfers)
    return workload


def fingerprint(workload) -> str:
    """A short hash of the whole workload: equal fingerprints, equal transfers."""
    text = "|".join(f"{t.sender}>{t.receiver}:{t.amount}" for batch in workload for t in batch)
    return hashlib.sha256(text.encode()).hexdigest()[:12]


def run_threads(worker, workload) -> tuple[Counter, float]:
    """Runs worker(transfers, barrier) on one thread per batch and adds up the
    Counters they return. The barrier holds every thread until all are ready,
    then releases them together, for as much overlap as possible."""
    barrier = threading.Barrier(len(workload))
    results = [Counter() for _ in workload]
    errors = []

    def run(index):
        # A thread's exception would only be printed, leaving its counts empty
        # and the totals quietly wrong. Keep it, and break the barrier so the
        # other threads stop instead of waiting forever.
        try:
            results[index] = worker(workload[index], barrier)
        except BaseException as err:
            errors.append(err)
            barrier.abort()

    threads = [threading.Thread(target=run, args=(i,)) for i in range(len(workload))]
    started = time.perf_counter()
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    if errors:
        # The first real error, not the BrokenBarrierError it caused in the others
        raise next((e for e in errors if not isinstance(e, threading.BrokenBarrierError)), errors[0])
    return sum(results, Counter()), time.perf_counter() - started


# -- the naive bank (step 2) -------------------------------------------------------

def naive_transfer(conn, sender_id: int, receiver_id: int, amount: Decimal,
                   think_seconds: float) -> bool:
    """One transfer the way a typical student bank project does it: read both
    balances, check funds in Python, wait, then write back balances computed
    in Python. Autocommit, no transaction, no locks. Returns True if accepted,
    False if refused for lack of funds.

    Deliberately broken, three ways:
      * Lost update: two threads read the sender at ₹1,000; one writes ₹900,
        the other ₹950, and the first debit is overwritten (money created).
        The same overwrite on a receiver loses money.
      * Check-then-act: the funds check uses a value that may be stale by the
        time the UPDATE lands.
      * No atomicity: each UPDATE commits on its own, so a crash between the
        two would make the money vanish.
    sp_transfer avoids all three: it locks both rows (SELECT ... FOR UPDATE)
    before reading the balance it checks, and commits both sides together."""
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT balance FROM naive_wallets WHERE id = %s", 
            (sender_id,)
        )
        sender_row = cursor.fetchone()

        cursor.execute(
            "SELECT balance FROM naive_wallets WHERE id = %s", 
            (receiver_id,)
        )
        receiver_row = cursor.fetchone()

        if sender_row is None or receiver_row is None:
            # Loud, not False: False is counted as "refused", and a setup bug
            # hiding among the refusals would make the numbers look plausible
            raise ValueError(f"wallet {sender_id} or {receiver_id} does not exist")

        sender_balance = sender_row[0]
        receiver_balance = receiver_row[0]

        if sender_balance < amount:
            return False

        time.sleep(think_seconds)

        new_sender_balance = sender_balance - amount
        new_receiver_balance = receiver_balance + amount

        cursor.execute(
            "UPDATE naive_wallets SET balance = %s WHERE id = %s",
            (new_sender_balance, sender_id)
        )
        cursor.execute(
            "UPDATE naive_wallets SET balance = %s WHERE id = %s",
            (new_receiver_balance, receiver_id)
        )
        return True
    finally:
        cursor.close()


def naive_wallet_id(index: int) -> int:
    return index + 1                # naive_wallets ids are 1..WALLETS


def setup_naive() -> None:
    """A fresh ledgerguard_race: naive_wallets with WALLETS rows of ₹1,000.
    No CHECK on balance, like the typical project, so overdrafts would show."""
    conn = connect()
    cur = conn.cursor()
    cur.execute(f"DROP DATABASE IF EXISTS {guard(NAIVE_DB)}")     # a constant, guarded name
    cur.execute(f"CREATE DATABASE {NAIVE_DB}")
    cur.execute(f"USE {NAIVE_DB}")
    cur.execute("CREATE TABLE naive_wallets (id INT PRIMARY KEY, balance DECIMAL(14,2) NOT NULL) "
                "ENGINE=InnoDB")
    cur.executemany("INSERT INTO naive_wallets (id, balance) VALUES (%s, %s)",
                    [(naive_wallet_id(i), OPENING_BALANCE) for i in range(WALLETS)])
    cur.close()
    conn.close()


def naive_balances() -> dict[int, Decimal]:
    """{wallet index: balance}, read after the run."""
    conn = connect(NAIVE_DB)
    cur = conn.cursor()
    cur.execute("SELECT id, balance FROM naive_wallets ORDER BY id")
    balances = {wallet_id - 1: balance for wallet_id, balance in cur.fetchall()}
    cur.close()
    conn.close()
    return balances


# -- measuring a run -------------------------------------------------------------

class RunResult(NamedTuple):
    version: str                    # "Naive" or "LedgerGuard"
    think_ms: int | None            # the naive pause; None for LedgerGuard
    accepted: int
    refused: int                    # not enough money (or, for LedgerGuard, a limit)
    deadlocks: int
    total_before: Decimal
    total_after: Decimal
    negative: int                   # wallets below zero
    wrong: int                      # wallets that don't match the accepted transfers
    seconds: float
    checks: str = "-"               # sp_verify_ledger, LedgerGuard only: "5/5 PASS"

    @property
    def created(self) -> Decimal:
        """Rupees created (positive) or lost (negative). A correct bank: 0."""
        return self.total_after - self.total_before


def expected_balances(accepted: list[Transfer]) -> dict[int, Decimal]:
    """What every wallet should hold if each accepted transfer had been applied
    in full: the opening balance, plus what it received, less what it sent."""
    balances = {i: OPENING_BALANCE for i in range(WALLETS)}
    for t in accepted:
        balances[t.sender] -= t.amount
        balances[t.receiver] += t.amount
    return balances


def measure(version, think_ms, counts, accepted, before, after, seconds, checks="-") -> RunResult:
    """Counts from the workers plus the balances before and after. `wrong`
    catches lost updates even when the total happens to net to zero (one wallet
    ₹50 too high, another ₹50 too low)."""
    expected = expected_balances(accepted)
    return RunResult(
        version=version, think_ms=think_ms,
        accepted=counts["accepted"], refused=counts["refused"], deadlocks=counts["deadlock"],
        total_before=sum(before.values()), total_after=sum(after.values()),
        negative=sum(1 for balance in after.values() if balance < 0),
        wrong=sum(1 for i in range(WALLETS) if after[i] != expected[i]),
        seconds=seconds, checks=checks)


def run_naive(workload, think_ms: int) -> RunResult:
    setup_naive()
    before = naive_balances()
    accepted: list[Transfer] = []            # list.append is thread-safe in CPython

    def worker(transfers, barrier):
        counts = Counter()
        conn = connect(NAIVE_DB)             # connect first, so only transfers race
        barrier.wait()
        try:
            for t in transfers:
                if naive_transfer(conn, naive_wallet_id(t.sender), naive_wallet_id(t.receiver),
                                  t.amount, think_ms / 1000):
                    counts["accepted"] += 1
                    accepted.append(t)
                else:
                    counts["refused"] += 1
        finally:
            conn.close()
        return counts

    counts, seconds = run_threads(worker, workload)
    return measure("Naive", think_ms, counts, accepted, before, naive_balances(), seconds)


# -- LedgerGuard (step 3) ----------------------------------------------------------

REFUSED_ERRNOS = {5006, 5030, 5031, 5032}   # funds, per-transfer limit, daily limit, new-payee cap
LOCK_ERRNOS = {1213, 1205}                  # deadlock, lock-wait timeout
RACE_COOLING_CAP = Decimal("1000000.00")


def setup_ledgerguard() -> list[int]:
    """A freshly loaded ledgerguard_test with WALLETS customers. Each wallet gets
    its ₹1,000 by a deposit through sp_transfer, so the ledger is consistent
    from the first row. Returns the wallets' account_ids, by wallet index.

    Every pair of wallets is a new payee here, so the new-payee cap is raised
    in this scratch copy only (as root, docs/SPEC.md section 5): otherwise it
    would refuse much of the workload and blur the comparison. Limits and the
    funds check stay as they are."""
    load_schema(LEDGER_DB)
    conn = connect(LEDGER_DB)
    cur = conn.cursor()
    cur.execute("UPDATE policies SET policy_value = %s WHERE policy_code = 'NEW_PAYEE_COOLING_CAP'",
                (RACE_COOLING_CAP,))
    cur.execute("SELECT account_id FROM accounts WHERE account_type = 'SYSTEM'")
    (system_account,) = cur.fetchone()
    account_ids = []
    for i in range(1, WALLETS + 1):
        cur.execute("INSERT INTO users (full_name, email, phone, password_hash) "
                    "VALUES (%s, %s, %s, 'race-test')",
                    (f"Race wallet {i}", f"race{i}@example.com", f"90000000{i:02d}"))
        cur.execute("INSERT INTO accounts (account_no, user_id) VALUES (%s, %s)",
                    (str(2_000_000_000 + i), cur.lastrowid))
        account_ids.append(cur.lastrowid)
        cur.execute("CALL sp_transfer(%s, %s, %s, %s, %s, @transfer_id, @result)",
                    (f"race-deposit-{i}", system_account, account_ids[-1], OPENING_BALANCE,
                     "Opening deposit"))
    cur.close()
    conn.close()
    return account_ids


def ledger_balances(account_ids) -> dict[int, Decimal]:
    """{wallet index: balance}."""
    conn = connect(LEDGER_DB)
    cur = conn.cursor()
    cur.execute("SELECT account_id, balance FROM accounts WHERE account_type = 'WALLET'")
    by_id = dict(cur.fetchall())
    cur.close()
    conn.close()
    return {i: by_id[account_id] for i, account_id in enumerate(account_ids)}


def ledger_check() -> str:
    """sp_verify_ledger's five checks, as '5/5 PASS'."""
    conn = connect(LEDGER_DB)
    cur = conn.cursor()
    cur.execute("CALL sp_verify_ledger()")
    results = [result for _name, _measured, result in cur.fetchall()]
    while cur.nextset():
        pass
    cur.close()
    conn.close()
    return f"{results.count('PASS')}/{len(results)} PASS"


def run_ledgerguard(workload) -> RunResult:
    account_ids = setup_ledgerguard()
    before = ledger_balances(account_ids)
    accepted: list[Transfer] = []

    def worker(transfers, barrier):
        counts = Counter()
        conn = connect(LEDGER_DB)
        cur = conn.cursor()
        barrier.wait()
        try:
            for t in transfers:
                # A fresh request key per transfer: each is a new payment, not a retry
                try:
                    cur.execute("CALL sp_transfer(%s, %s, %s, %s, NULL, @transfer_id, @result)",
                                (uuid.uuid4().hex, account_ids[t.sender], account_ids[t.receiver],
                                 t.amount))
                except mysql.connector.Error as err:
                    # No retry here, unlike the app's call_transfer: a retry
                    # would hide exactly what this run is counting
                    if err.errno in REFUSED_ERRNOS:
                        counts["refused"] += 1
                    elif err.errno in LOCK_ERRNOS:
                        counts["deadlock"] += 1
                    else:
                        raise                # anything else is a bug: stop the run
                else:
                    counts["accepted"] += 1
                    accepted.append(t)
        finally:
            cur.close()
            conn.close()
        return counts

    counts, seconds = run_threads(worker, workload)
    return measure("LedgerGuard", None, counts, accepted, before, ledger_balances(account_ids),
                   seconds, checks=ledger_check())


# -- the report --------------------------------------------------------------------

def print_results(results: list[RunResult]) -> None:
    header = (f"{'Version':<12}{'Think':>7}{'Accepted':>10}{'Refused':>9}{'Before':>14}"
              f"{'After':>14}{'Created/lost':>15}{'Negative':>10}{'Wrong':>7}{'Deadlocks':>11}"
              f"{'Ledger check':>14}{'Seconds':>9}")
    print(header)
    print("-" * len(header))
    for r in results:
        think = "-" if r.think_ms is None else f"{r.think_ms} ms"
        print(f"{r.version:<12}{think:>7}{r.accepted:>10}{r.refused:>9}{inr(r.total_before):>14}"
              f"{inr(r.total_after):>14}{inr(r.created):>15}{r.negative:>10}{r.wrong:>7}"
              f"{r.deadlocks:>11}{r.checks:>14}{r.seconds:>9.2f}")


def group(results: list[RunResult]) -> list[tuple[str, list[RunResult]]]:
    """Runs grouped by setting, in run order: one group per naive think time,
    then LedgerGuard."""
    groups: dict[str, list[RunResult]] = {}
    for r in results:
        label = "LedgerGuard" if r.think_ms is None else f"Naive, {r.think_ms} ms think"
        groups.setdefault(label, []).append(r)
    return list(groups.items())


def summary(results: list[RunResult]) -> list[str]:
    """One line per setting: the range and median of money created or lost
    across runs (interleavings differ from run to run, so one run proves little)."""
    lines = []
    for label, runs in group(results):
        created = sorted(r.created for r in runs)
        wrong = sorted(r.wrong for r in runs)
        line = (f"{label}: {len(runs)} run(s), created/lost median {inr(median(created))} "
                f"(range {inr(created[0])} to {inr(created[-1])}), wrong wallets median "
                f"{median(wrong)}, deadlocks {sum(r.deadlocks for r in runs)}")
        if runs[0].version == "LedgerGuard":
            line += f", ledger check {', '.join(sorted({r.checks for r in runs}))}"
        lines.append(line)
    return lines


# -- the chart and its table view (step 4) -------------------------------------------

# Chart colours: categorical slots 2 (orange) and 1 (blue) of the dataviz
# reference palette, validated together for colour-blind separation and
# contrast on the light surface. They mark which system, not good or bad.
COLOURS = {"Naive": "#eb6834", "LedgerGuard": "#2a78d6"}
SURFACE, INK, INK_2, MUTED, GRID, BASELINE = (
    "#fcfcfb", "#0b0b0b", "#52514e", "#898781", "#e1e0d9", "#c3c2b7")


def save_chart(results: list[RunResult], path: Path, subtitle: str) -> None:
    """Two panels, never one dual-axis plot: rupees created or lost, and
    wallets with a wrong balance. Bars are the median across runs, dots are
    the individual runs, so the spread between interleavings stays visible."""
    import matplotlib
    matplotlib.use("Agg")                    # draw to a file; no window
    import matplotlib.pyplot as plt
    from matplotlib.patches import Patch
    from matplotlib.ticker import FuncFormatter

    plt.rcParams.update({"font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 10})
    groups = group(results)
    runs = max(len(rs) for _, rs in groups)
    fig, axes = plt.subplots(1, 2, figsize=(10.5, 4.8), dpi=200)
    fig.patch.set_facecolor(SURFACE)
    panels = [
        ("Rupees created or lost", lambda r: r.created, lambda v: inr(v),
         lambda v, _: inr(Decimal(v).quantize(Decimal("1"))).replace(".00", "")),
        ("Wallets with a wrong balance (of 10)", lambda r: r.wrong, str,
         lambda v, _: f"{v:.0f}"),
    ]
    for ax, (title, value, label, ticks) in zip(axes, panels):
        ax.set_facecolor(SURFACE)
        for x, (name, group_runs) in enumerate(groups):
            colour = COLOURS[group_runs[0].version]
            values = [value(r) for r in group_runs]
            middle = median(values)
            # float() only to place marks on the axes; every printed value stays Decimal
            ax.bar(x, float(middle), width=0.5, color=colour, zorder=2)
            if middle == 0:
                # A zero-height bar is invisible: a stub on the baseline keeps
                # the series (and the legend's colour) findable
                ax.hlines(0, x - 0.25, x + 0.25, color=colour, linewidth=5, zorder=2.5)
            # Runs as dark dots with a surface ring: they read the same on the bar
            # and above it, and the bar's colour already says which system
            spread = [x + (i - (len(values) - 1) / 2) * 0.06 for i in range(len(values))]
            ax.scatter(spread, [float(v) for v in values], s=30, color=INK_2,
                       edgecolors=SURFACE, linewidths=1.5, zorder=3)
            # The median, beside the bar at the bar's height (not above the highest dot)
            ax.annotate(label(middle), (x + 0.27, float(middle)), xytext=(4, 0),
                        textcoords="offset points", ha="left", va="center", color=INK,
                        fontsize=9.5, fontweight="bold")
        ax.set_title(title, loc="left", color=INK, fontsize=11, pad=10)
        ax.set_xticks(range(len(groups)), [name.replace(", ", "\n") for name, _ in groups],
                      color=INK_2)
        ax.yaxis.set_major_formatter(FuncFormatter(ticks))
        ax.tick_params(axis="y", colors=MUTED, length=0)
        ax.tick_params(axis="x", length=0)
        ax.grid(axis="y", color=GRID, linewidth=0.8, zorder=0)
        ax.axhline(0, color=BASELINE, linewidth=1, zorder=1)
        for side in ("top", "right", "left", "bottom"):
            ax.spines[side].set_visible(False)
        ax.margins(y=0.15)
        ax.set_ylim(bottom=min(0, ax.get_ylim()[0]))
    axes[1].set_ylim(0, WALLETS + 1)

    fig.suptitle("The same concurrent transfers, two designs", x=0.01, ha="left",
                 color=INK, fontsize=14, fontweight="bold")
    runs_text = "1 run" if runs == 1 else f"{runs} runs"
    fig.text(0.01, 0.905, f"{subtitle} · bars: median of {runs_text}, dots: each run",
             color=INK_2, fontsize=9.5)
    fig.legend(handles=[Patch(color=COLOURS["Naive"], label="Naive bank (read, check, write)"),
                        Patch(color=COLOURS["LedgerGuard"], label="LedgerGuard (sp_transfer)")],
               loc="upper right", bbox_to_anchor=(0.995, 0.995), frameon=False,
               labelcolor=INK_2, fontsize=9.5)
    fig.tight_layout(rect=(0, 0, 1, 0.9))
    path.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(path, facecolor=SURFACE)
    plt.close(fig)


def save_table(results: list[RunResult], path: Path, workload_line: str) -> None:
    """The chart's table view, in Markdown: every run, then the summary."""
    lines = ["# Race demonstration results", "",
             f"Generated by `scripts/race_test.py` on {time.strftime('%d %b %Y, %H:%M')}.", "",
             workload_line, "",
             "| Version | Think | Accepted | Refused | Before | After | Created/lost | Negative "
             "| Wrong | Deadlocks | Ledger check | Seconds |",
             "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | --- | ---: |"]
    for r in results:
        think = "-" if r.think_ms is None else f"{r.think_ms} ms"
        lines.append(f"| {r.version} | {think} | {r.accepted} | {r.refused} | {inr(r.total_before)} "
                     f"| {inr(r.total_after)} | {inr(r.created)} | {r.negative} | {r.wrong} "
                     f"| {r.deadlocks} | {r.checks} | {r.seconds:.2f} |")
    lines += ["", "## Summary", ""] + [f"- {line}" for line in summary(results)]
    lines += ["", "Created/lost is the total after minus the total before; a correct bank keeps "
              "it at ₹0.00. Wrong counts wallets whose final balance differs from what the "
              "accepted transfers imply (lost updates). Thread interleavings differ between "
              "runs, so the naive numbers vary from run to run."]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


# -- main ----------------------------------------------------------------------------

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--threads", type=int, default=20, help="concurrent threads (default 20)")
    parser.add_argument("--per-thread", type=int, default=25, help="transfers per thread (default 25)")
    parser.add_argument("--seed", type=int, default=42, help="workload seed (default 42)")
    parser.add_argument("--think-ms", type=int, nargs="+", default=[0, 5],
                        help="naive version's pause between read and write, one run per value "
                             "(default: 0 5)")
    parser.add_argument("--runs", type=int, default=1,
                        help="repeat each setting this many times; interleavings differ (default 1)")
    parser.add_argument("--chart", type=Path, default=ROOT / "docs" / "race-result.png",
                        help="where to save the chart (default docs/race-result.png)")
    parser.add_argument("--table", type=Path, default=ROOT / "docs" / "race-result.md",
                        help="where to save the table view (default docs/race-result.md)")
    parser.add_argument("--no-save", action="store_true", help="print only; save no chart or table")
    return parser.parse_args(argv)


def main(argv=None):
    args = parse_args(argv)
    workload = make_workload(args.seed, args.threads, args.per_thread)
    total = sum(t.amount for batch in workload for t in batch)
    workload_line = (f"Workload: {args.threads} threads x {args.per_thread} transfers = "
                     f"{args.threads * args.per_thread}, {inr(total)} in all, seed {args.seed}, "
                     f"fingerprint {fingerprint(workload)}. Each version starts with {WALLETS} "
                     f"wallets of {inr(OPENING_BALANCE)}.")
    print(workload_line + "\n")
    results = []
    for think_ms in args.think_ms:
        for _ in range(args.runs):
            results.append(run_naive(workload, think_ms))
    for _ in range(args.runs):
        results.append(run_ledgerguard(workload))
    print_results(results)
    print("\nCreated/lost: total after minus total before (a correct bank: ₹0.00). "
          "Wrong: wallets whose balance doesn't match the transfers that were accepted.\n")
    for line in summary(results):
        print(line)
    if not args.no_save:
        subtitle = (f"{args.threads} threads × {args.per_thread} transfers, {WALLETS} wallets of "
                    f"{inr(OPENING_BALANCE)}, seed {args.seed}")
        save_chart(results, args.chart, subtitle)
        save_table(results, args.table, workload_line)
        print(f"\nSaved {args.chart} and {args.table}")
    return results


if __name__ == "__main__":
    main()
