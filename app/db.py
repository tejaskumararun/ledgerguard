"""Connection pool, query helpers, and the one place where MySQL errors
become messages for users (docs/SPEC.md section 3.5)."""
import logging

import mysql.connector
from fastapi import Request
from mysql.connector.errors import PoolError
from mysql.connector.pooling import MySQLConnectionPool

from app.config import Settings

log = logging.getLogger("ledgerguard.db")


def create_pool(settings: Settings) -> MySQLConnectionPool:
    """Opens pool_size connections now, so a wrong password fails at startup.
    pool_reset_session clears session variables (such as @app_user_id) each
    time a connection goes back, so one user's id never leaks into the next
    request. autocommit: the procedures start and commit their own transactions."""
    return MySQLConnectionPool(
        pool_name="ledgerguard",
        pool_size=settings.pool_size,
        pool_reset_session=True,
        host=settings.db_host,
        port=settings.db_port,
        database=settings.db_name,
        user=settings.db_user,
        password=settings.db_password,
        autocommit=True,
    )


def get_conn(request: Request):
    """FastAPI dependency: one pooled connection per request. FastAPI caches a
    dependency for the length of a request, so current_user and the route get
    the same connection, and @app_user_id is set once for both."""
    conn = request.app.state.pool.get_connection()
    try:
        cur = conn.cursor()
        cur.execute("SET @app_user_id = %s", (request.session.get("user_id"),))
        cur.close()
        yield conn
    finally:
        conn.close()                # back to the pool, which resets the session


# -- query helpers -------------------------------------------------------------

def fetch_one(conn, sql, params=()):
    cur = conn.cursor(dictionary=True)
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.fetchall()                  # drain, so the connection is ready for the next statement
    cur.close()
    return row


def fetch_all(conn, sql, params=()):
    cur = conn.cursor(dictionary=True)
    cur.execute(sql, params)
    rows = cur.fetchall()
    cur.close()
    return rows


def house_accounts(pool) -> dict[str, int]:
    """{'SYSTEM': id, 'FEES': id}, looked up once at startup by type rather
    than hard-coded (docs/SPEC.md 3.2). Deposits come from SYSTEM."""
    conn = pool.get_connection()
    try:
        rows = fetch_all(conn, "SELECT account_type, account_id FROM accounts "
                               "WHERE account_type IN ('SYSTEM', 'FEES')")
    finally:
        conn.close()
    return {row["account_type"]: row["account_id"] for row in rows}


# -- procedure calls ---------------------------------------------------------------

RETRY_ONCE = (1213, 1205)           # deadlock, lock-wait timeout


def call_transfer(conn, request_key, from_account_id, to_account_id, amount, note=None):
    """CALL sp_transfer and read its OUT parameters. Returns (transfer_id,
    'CREATED' or 'REPLAYED'). The procedure runs its own transaction, so the
    connection must be in autocommit with no transaction open (rule 9).
    A deadlock or lock-wait timeout is retried once. That is safe only because
    of the request key: if the first try did commit, the retry is REPLAYED."""
    for attempt in (1, 2):
        cur = conn.cursor()
        try:
            cur.execute("CALL sp_transfer(%s, %s, %s, %s, %s, @transfer_id, @result)",
                        (request_key, from_account_id, to_account_id, amount, note))
            cur.execute("SELECT @transfer_id, @result")
            transfer_id, result = cur.fetchone()
            return int(transfer_id), result
        except mysql.connector.Error as err:
            if err.errno not in RETRY_ONCE or attempt == 2:
                raise
            log.warning("sp_transfer hit %s, retrying once", err.errno)
        finally:
            cur.close()


def call_procedure(conn, sql, params=()) -> list[dict]:
    """CALL a procedure that returns at most one result set. fetchall() reads
    it, then nextset() drains the CALL's final status, so the connection is
    clean for the next statement. (Not the deprecated callproc/stored_results.)"""
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(sql, params)
        rows = cur.fetchall() if cur.with_rows else []
        while cur.nextset():
            pass
        return rows
    finally:
        cur.close()


def call_set_limit(conn, account_id, actor_id, limit_type, amount):
    """CALL sp_set_limit. Returns (effective_from, pending). A DATETIME OUT
    parameter comes back as text, so it is cast. A lowered limit gets the
    call's own NOW(6), a raise NOW(6) + the delay, so 'later than now' means
    the new limit is still pending (and stays right if the delay is 0)."""
    cur = conn.cursor()
    try:
        cur.execute("CALL sp_set_limit(%s, %s, %s, %s, @effective_from)",
                    (account_id, actor_id, limit_type, amount))
        cur.execute("SELECT CAST(@effective_from AS DATETIME(6)), "
                    "       CAST(@effective_from AS DATETIME(6)) > NOW(6)")
        effective_from, pending = cur.fetchone()
        return effective_from, bool(pending)
    finally:
        cur.close()


# -- errors ----------------------------------------------------------------------

# errno -> (message, HTTP status). A message of None means the procedure's own
# message is written for users and is shown as it is, with Rs replaced by ₹.
ERRORS = {
    5000: ("This form expired. Reload the page and try again.", 400),
    5001: ("Enter an amount greater than zero.", 400),
    5002: ("You can't send money to your own wallet.", 400),
    5003: ("No wallet has that account number.", 404),
    5004: ("Your wallet is frozen. Contact support.", 403),
    5005: ("That wallet can't receive money right now.", 409),
    5006: (None, 409),
    5007: ("This form was already used for a different payment. Start again.", 409),
    5008: ("That account can't be used.", 400),
    5020: ("Alert not found.", 404),
    5021: ("Someone already reviewed this alert.", 409),
    5022: ("You can't review alerts.", 403),
    5023: ("Choose Confirm fraud or False alarm.", 400),
    5030: (None, 409),
    5031: (None, 409),
    5032: (None, 409),
    5033: ("Enter a limit greater than zero.", 400),
    5040: (None, 400),
    5041: (None, 403),
    5042: ("Request not found.", 404),
    5043: ("Someone already decided this request.", 409),
    5044: ("A different person must decide your request.", 403),
    5045: (None, 409),
    5046: (None, 409),
    5047: (None, 404),
    5048: (None, 400),
    5049: (None, 409),
    3819: ("One of the values is not allowed.", 400),      # CHECK failed (MySQL)
    4025: ("One of the values is not allowed.", 400),      # CHECK failed (MariaDB)
    1062: ("That value is already in use.", 409),          # routes name the field
    1205: ("The system is busy. Try again in a moment.", 503),
    1213: ("The system is busy. Try again in a moment.", 503),
}

SERVER_ERROR = ("Something went wrong on our side. Please try again.", 500)


def user_message(err: mysql.connector.Error) -> tuple[str, int]:
    """Turns a database error into (message for the user, HTTP status).
    Anything unexpected, including 5010 and 5012 (a write to append-only
    history) and privilege errors, is a code bug: log it and show a 500."""
    if isinstance(err, PoolError):
        return ERRORS[1205]
    if err.errno in ERRORS:
        message, status = ERRORS[err.errno]
        if message is None:
            message = err.msg.replace("Rs ", "₹")
        return message, status
    log.error("Unexpected database error %s: %s", err.errno, err.msg)
    return SERVER_ERROR
