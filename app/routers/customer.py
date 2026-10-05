"""Customer pages. The wallet is always user["account_id"], taken from the
logged-in user, never from a form or URL."""
from fastapi import APIRouter, Depends, Request

from app.db import fetch_all, fetch_one, get_conn
from app.security import require_customer
from app.templating import render

router = APIRouter()


@router.get("/dashboard")
def dashboard(request: Request, user: dict = Depends(require_customer), conn=Depends(get_conn)):
    account_id = user["account_id"]
    account = fetch_one(conn,
                        "SELECT account_no, status, balance FROM accounts WHERE account_id = %s",
                        (account_id,))
    # The view decides which limit is in force (a due raise, the wallet's own,
    # or the default), the same way sp_transfer does, so the page always
    # shows the limit the procedure will enforce.
    limits = {row["limit_type"]: row for row in fetch_all(
        conn,
        "SELECT limit_type, effective_amount, pending_amount, pending_from, is_default "
        "FROM v_effective_limits WHERE account_id = %s",
        (account_id,))}
    # Ledger lines carry the signed amount from this wallet's side (a
    # withdrawal's includes its fee). The (account_id, transfer_id) unique key
    # lets MySQL read the newest 10 straight from the index, without a sort.
    entries = fetch_all(
        conn,
        "SELECT d.transfer_id, d.created_at, d.transfer_type, d.note, d.fee, le.amount, "
        "       IF(le.amount < 0, d.to_name, d.from_name) AS counterparty "
        "FROM ledger_entries le "
        "JOIN v_transfer_details d ON d.transfer_id = le.transfer_id "
        "WHERE le.account_id = %s "
        "ORDER BY le.transfer_id DESC LIMIT 10",
        (account_id,))
    return render(request, "dashboard.html",
                  {"account": account, "limits": limits, "entries": entries})
