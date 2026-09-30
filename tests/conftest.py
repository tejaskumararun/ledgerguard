"""Shared fixtures for the database tests.

Every test gets a freshly loaded copy of db/schema.sql in a separate test
database (ledgerguard_test by default), so tests never touch your demo data
and never depend on each other.

Connection settings come from environment variables (or from .env in the
project root, if python-dotenv is installed):
    LG_TEST_DB_HOST      default: LG_DB_HOST, else 127.0.0.1
    LG_TEST_DB_PORT      default: LG_DB_PORT, else 3306
    LG_TEST_DB_USER      default: root
    LG_TEST_DB_PASSWORD  default: empty
    LG_TEST_DB_NAME      default: ledgerguard_test

The test user must be able to drop and create databases and create triggers
and procedures (root is fine on a laptop). The `mysql` command-line client must
be on PATH, because the schema file uses DELIMITER, which Python drivers
cannot run.
"""
import os
import re
import subprocess
import uuid
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import mysql.connector
import pytest

ROOT = Path(__file__).resolve().parents[1]
SCHEMA = ROOT / "db" / "schema.sql"

try:
    from dotenv import load_dotenv
    load_dotenv(ROOT / ".env")
except ImportError:
    pass

TEST_DB = os.getenv("LG_TEST_DB_NAME", "ledgerguard_test")


def server_config():
    return {
        "host": os.getenv("LG_TEST_DB_HOST", os.getenv("LG_DB_HOST", "127.0.0.1")),
        "port": int(os.getenv("LG_TEST_DB_PORT", os.getenv("LG_DB_PORT", "3306"))),
        "user": os.getenv("LG_TEST_DB_USER", "root"),
        "password": os.getenv("LG_TEST_DB_PASSWORD", ""),
    }


def connect(**overrides):
    cfg = server_config()
    cfg.update(database=TEST_DB, autocommit=True)
    cfg.update(overrides)
    return mysql.connector.connect(**cfg)


def run_sql_file(path, db_name=TEST_DB, replacements=None):
    """Run a .sql file with the mysql client, pointed at db_name instead of
    ledgerguard. `replacements` maps literal strings to substitutes."""
    text = Path(path).read_text(encoding="utf-8")
    text = re.sub(r"\b(DROP DATABASE IF EXISTS|CREATE DATABASE|USE)\s+ledgerguard\b",
                  rf"\1 {db_name}", text)
    for old, new in (replacements or {}).items():
        text = text.replace(old, new)
    cfg = server_config()
    cmd = ["mysql", f"--host={cfg['host']}", f"--port={cfg['port']}",
           f"--user={cfg['user']}", "--default-character-set=utf8mb4"]
    env = dict(os.environ, MYSQL_PWD=cfg["password"])
    subprocess.run(cmd, input=text.encode("utf-8"), env=env, check=True, capture_output=True)


class Bank:
    """Small helper around one autocommit connection."""

    def __init__(self, conn):
        self.conn = conn
        self.system_account = self.scalar(
            "SELECT account_id FROM accounts WHERE account_type = 'SYSTEM'")
        self.fees_account = self.scalar(
            "SELECT account_id FROM accounts WHERE account_type = 'FEES'")

    # -- plain SQL -------------------------------------------------------------
    def rows(self, sql, params=()):
        cur = self.conn.cursor(dictionary=True)
        cur.execute(sql, params)
        result = cur.fetchall()
        cur.close()
        return result

    def scalar(self, sql, params=()):
        cur = self.conn.cursor()
        cur.execute(sql, params)
        row = cur.fetchone()
        cur.fetchall()
        cur.close()
        return row[0] if row else None

    def execute(self, sql, params=()):
        cur = self.conn.cursor()
        cur.execute(sql, params)
        count = cur.rowcount
        cur.close()
        return count

    def call(self, proc, args=()):
        """CALL a procedure and return its result sets, each a list of dicts."""
        placeholders = ", ".join(["%s"] * len(args))
        cur = self.conn.cursor(dictionary=True)
        cur.execute(f"CALL {proc}({placeholders})", tuple(args))
        result_sets = []
        while True:
            if cur.with_rows:
                result_sets.append(cur.fetchall())
            if not cur.nextset():
                break
        cur.close()
        return result_sets

    # -- people and wallets ----------------------------------------------------
    def add_user(self, name, role="CUSTOMER"):
        tag = uuid.uuid4().int
        phone = str(9000000000 + tag % 999999999)
        email = f"user{tag % 10**12}@example.com"
        self.execute(
            "INSERT INTO users (full_name, email, phone, password_hash, role) "
            "VALUES (%s, %s, %s, 'test-hash', %s)", (name, email, phone, role))
        return self.scalar("SELECT LAST_INSERT_ID()")

    def open_wallet(self, user_id):
        account_no = str(2000000000 + uuid.uuid4().int % 7999999999)
        self.execute("INSERT INTO accounts (account_no, user_id) VALUES (%s, %s)",
                     (account_no, user_id))
        return self.scalar("SELECT LAST_INSERT_ID()")

    def customer(self, name, deposit=None):
        user_id = self.add_user(name)
        account_id = self.open_wallet(user_id)
        if deposit:
            self.deposit(account_id, deposit)
        return user_id, account_id

    # -- money -----------------------------------------------------------------
    def transfer(self, from_id, to_id, amount, key=None, note=None):
        """Returns (transfer_id, 'CREATED' | 'REPLAYED'). OUT parameters are read
        back through session variables, which works with any MySQL driver."""
        key = key or str(uuid.uuid4())
        cur = self.conn.cursor()
        cur.execute("CALL sp_transfer(%s, %s, %s, %s, %s, @transfer_id, @result)",
                    (key, from_id, to_id, Decimal(str(amount)), note))
        cur.execute("SELECT @transfer_id, @result")
        transfer_id, result = cur.fetchone()
        cur.close()
        return int(transfer_id), result

    def deposit(self, account_id, amount, key=None):
        return self.transfer(self.system_account, account_id, amount, key=key)

    def withdraw(self, account_id, amount, key=None):
        return self.transfer(account_id, self.system_account, amount, key=key)

    def balance(self, account_id):
        return self.scalar("SELECT balance FROM accounts WHERE account_id = %s", (account_id,))

    def status(self, account_id):
        return self.scalar("SELECT status FROM accounts WHERE account_id = %s", (account_id,))

    def add_payee(self, user_id, account_id, nickname, added_at: datetime = None):
        if added_at is None:
            self.execute("INSERT INTO payees (user_id, payee_account_id, nickname) VALUES (%s, %s, %s)",
                         (user_id, account_id, nickname))
        else:
            self.execute("INSERT INTO payees (user_id, payee_account_id, nickname, added_at) "
                         "VALUES (%s, %s, %s, %s)", (user_id, account_id, nickname, added_at))

    # -- limits, freezing and approvals -----------------------------------------
    def set_limit(self, account_id, actor_id, limit_type, amount):
        """Returns when the new limit takes effect."""
        cur = self.conn.cursor()
        cur.execute("CALL sp_set_limit(%s, %s, %s, %s, @effective_from)",
                    (account_id, actor_id, limit_type, Decimal(str(amount))))
        cur.execute("SELECT CAST(@effective_from AS DATETIME(6))")   # session variables lose their type
        (effective_from,) = cur.fetchone()
        cur.close()
        return effective_from

    def limit(self, account_id, limit_type):
        return self.rows("SELECT * FROM v_effective_limits WHERE account_id = %s AND limit_type = %s",
                         (account_id, limit_type))[0]

    def freeze(self, account_id, actor_id):
        self.call("sp_freeze_wallet", (account_id, actor_id))

    def request(self, actor_id, change_type, target_id, field=None, new_value=None,
                reason="Test reason"):
        cur = self.conn.cursor()
        cur.execute("CALL sp_request_change(%s, %s, %s, %s, %s, %s, @approval_id)",
                    (actor_id, change_type, target_id, field, new_value, reason))
        cur.execute("SELECT @approval_id")
        (approval_id,) = cur.fetchone()
        cur.close()
        return int(approval_id)

    def decide(self, approval_id, checker_id, decision="APPROVE", note=None):
        """Returns the reversal's transfer_id for an approved reversal, else None."""
        cur = self.conn.cursor()
        cur.execute("CALL sp_decide_change(%s, %s, %s, %s, @result_id)",
                    (approval_id, checker_id, decision, note))
        cur.execute("SELECT @result_id")
        (result_id,) = cur.fetchone()
        cur.close()
        return int(result_id) if result_id is not None else None

    def approval(self, approval_id):
        return self.rows("SELECT * FROM approval_requests WHERE approval_id = %s", (approval_id,))[0]

    # -- fraud and checks --------------------------------------------------------
    def alerts(self, rule_code=None):
        sql = ("SELECT a.*, r.rule_code FROM fraud_alerts a "
               "JOIN fraud_rules r ON r.rule_id = a.rule_id")
        params = ()
        if rule_code:
            sql += " WHERE r.rule_code = %s"
            params = (rule_code,)
        return self.rows(sql + " ORDER BY a.alert_id", params)

    def verify(self):
        results = self.call("sp_verify_ledger")
        return {row["check_name"]: row["result"] for row in results[0]}

    def set_clock(self, when: datetime):
        """Pretend the session's current time is `when` (affects NOW() and defaults)."""
        self.execute("SET TIMESTAMP = UNIX_TIMESTAMP(%s)", (when.strftime("%Y-%m-%d %H:%M:%S"),))

    def reset_clock(self):
        self.execute("SET TIMESTAMP = DEFAULT")

    def act_as(self, user_id):
        self.execute("SET @app_user_id = %s", (user_id,))


@pytest.fixture
def fresh_db():
    run_sql_file(SCHEMA)
    yield TEST_DB


@pytest.fixture
def bank(fresh_db):
    conn = connect()
    yield Bank(conn)
    conn.close()
