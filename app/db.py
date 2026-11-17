import mysql.connector
from fastapi import Request
from mysql.connector.pooling import MySQLConnectionPool

from app.config import Settings


def create_pool(settings: Settings) -> MySQLConnectionPool:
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
    conn = request.app.state.pool.get_connection()
    try:
        # the audit triggers read @app_user_id to know who made a change
        cur = conn.cursor()
        cur.execute("SET @app_user_id = %s", (request.session.get("user_id"),))
        cur.close()
        yield conn
    finally:
        conn.close()


def fetch_one(conn, sql, params=()):
    cur = conn.cursor(dictionary=True)
    cur.execute(sql, params)
    row = cur.fetchone()
    cur.fetchall()
    cur.close()
    return row


def fetch_all(conn, sql, params=()):
    cur = conn.cursor(dictionary=True)
    cur.execute(sql, params)
    rows = cur.fetchall()
    cur.close()
    return rows


def execute(conn, sql, params=()) -> int:
    cur = conn.cursor()
    cur.execute(sql, params)
    count = cur.rowcount
    cur.close()
    return count


def call_transfer(conn, request_key, from_id, to_id, amount, note=None) -> int:
    cur = conn.cursor()
    try:
        cur.execute("CALL sp_transfer(%s, %s, %s, %s, %s, @transfer_id, @result)",
                    (request_key, from_id, to_id, amount, note))
        cur.execute("SELECT @transfer_id, @result")
        transfer_id, result = cur.fetchone()
        return int(transfer_id)
    finally:
        cur.close()


def call_procedure(conn, sql, params=()) -> list[dict]:
    cur = conn.cursor(dictionary=True)
    try:
        cur.execute(sql, params)
        rows = cur.fetchall() if cur.with_rows else []
        while cur.nextset():
            pass
        return rows
    finally:
        cur.close()


def limits(conn, account_id) -> dict:
    # the wallet's own limit if it set one, otherwise the default from policies
    result = {}
    for limit_type in ("PER_TRANSFER", "DAILY"):
        own = fetch_one(conn, "SELECT current_amount FROM wallet_limits "
                              "WHERE account_id = %s AND limit_type = %s", (account_id, limit_type))
        if own:
            result[limit_type] = {"amount": own["current_amount"], "is_default": False}
        else:
            default = fetch_one(conn, "SELECT policy_value FROM policies WHERE policy_code = %s",
                                (f"DEFAULT_{limit_type}_LIMIT",))
            result[limit_type] = {"amount": default["policy_value"], "is_default": True}
    return result


def recent_entries(conn, account_id, limit=10) -> list[dict]:
    return fetch_all(
        conn,
        "SELECT d.transfer_id, d.created_at, d.transfer_type, d.note, le.amount, "
        "       IF(le.amount < 0, d.to_name, d.from_name) AS counterparty "
        "FROM ledger_entries le "
        "JOIN v_transfer_details d ON d.transfer_id = le.transfer_id "
        "WHERE le.account_id = %s "
        "ORDER BY le.transfer_id DESC LIMIT %s",
        (account_id, limit))


def house_accounts(pool) -> dict:
    conn = pool.get_connection()
    try:
        rows = fetch_all(conn, "SELECT account_type, account_id FROM accounts "
                               "WHERE account_type IN ('SYSTEM', 'FEES')")
    finally:
        conn.close()
    return {row["account_type"]: row["account_id"] for row in rows}


# MySQL error number -> (message, HTTP status). None means show the procedure's own message.
ERRORS = {
    5001: ("Enter an amount greater than zero.", 400),
    5002: ("You can't send money to your own wallet.", 400),
    5003: ("No wallet has that account number.", 404),
    5004: ("Your wallet is frozen. Contact support.", 403),
    5005: ("That wallet can't receive money right now.", 409),
    5006: (None, 409),
    5008: ("That account can't be used.", 400),
    5020: ("Alert not found.", 404),
    5021: ("Someone already reviewed this alert.", 409),
    5023: ("Choose Confirm fraud or False alarm.", 400),
    5030: (None, 409),
    5031: (None, 409),
    1062: ("This form was already submitted.", 409),
    3819: ("One of the values is not allowed.", 400),
}


def user_message(err: mysql.connector.Error) -> tuple[str, int]:
    if err.errno in ERRORS:
        message, status = ERRORS[err.errno]
        if message is None:
            message = err.msg.replace("Rs ", "₹")
        return message, status
    return "Something went wrong. Please try again.", 500
