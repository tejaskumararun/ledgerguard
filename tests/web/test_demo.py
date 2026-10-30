"""Milestone 3, step 12: the demonstration (docs/SPEC.md section 7, steps 1 to 7,
plus the ledger check) as one test, in order, on fresh seed data. If any part
of the story breaks, this fails before the live demo does."""
import re

from tests.web.helpers import csrf_from, login, logout, request_key_from, scalar, text_of

PRIYA_NO, ROHAN_NO = "5830461279", "6194827305"
AARAV, ROHAN, KABIR = 3, 5, 7


def switch(client, email):
    logout(client)
    login(client, email)


def send(client, account_no, amount, key_page=None):
    page = key_page or client.get("/send")
    return client.post("/send", data={"account_no": account_no, "amount": amount, "note": "",
                                      "request_key": request_key_from(page),
                                      "csrf_token": csrf_from(page)})


def post(client, path, form_page, **data):
    return client.post(path, data={**data, "csrf_token": csrf_from(client.get(form_page))})


def test_the_demonstration_runs_end_to_end(client, root_conn):
    c = client

    # 1. Priya: the dashboard with her limits, the statement with the ₹5 ATM fee
    login(c, "priya@example.com")
    dashboard = text_of(c.get("/dashboard"))
    assert "₹5,645.00" in dashboard and "₹25,000.00 default" in dashboard
    assert "fee ₹5.00" in text_of(c.get("/statement"))

    # 2. Send ₹100 to Rohan and double-click Send: one transfer, one receipt
    form = c.get("/send")
    first, second = send(c, ROHAN_NO, "100", form), send(c, ROHAN_NO, "100", form)
    assert first.headers["location"] == second.headers["location"]
    assert scalar(root_conn, "SELECT COUNT(*) FROM transfers WHERE idempotency_key = %s",
                  (request_key_from(form),)) == 1

    # 3. Spending controls
    switch(c, "rohan@example.com")
    assert "Above your per-transfer limit of ₹2,000.00" in send(c, PRIYA_NO, "2500").text
    switch(c, "kabir@example.com")
    assert "New recipient: at most ₹5,000.00" in send(c, ROHAN_NO, "6000").text
    switch(c, "ananya@example.com")
    dashboard = text_of(c.get("/dashboard"))
    assert "Raising to ₹1,00,000.00 from" in dashboard
    assert "₹12,000.00 is on hold" in dashboard and "On hold for review" in dashboard

    # 4. Vikram: six open alerts, four of them on payments held for review.
    #    Confirming the balance drain stops Aarav's withdrawal and freezes him;
    #    a false alarm on Ananya's new-payee alert releases her ₹12,000 to Kabir
    switch(c, "analyst@example.com")
    open_alerts = c.get("/analyst/alerts?status=OPEN").text
    assert len(re.findall(r'<tr class="alert-row">', open_alerts)) == 6
    assert open_alerts.count('class="held">on hold') == 4

    def alert_for(rule_code):
        return scalar(root_conn, "SELECT a.alert_id FROM fraud_alerts a JOIN fraud_rules r USING (rule_id) "
                                 "WHERE r.rule_code = %s", (rule_code,))

    drain, new_payee = alert_for("BALANCE_DRAIN"), alert_for("NEW_PAYEE_LARGE")
    post(c, f"/analyst/alerts/{drain}/review", f"/analyst/alerts/{drain}", decision="CONFIRMED_FRAUD")
    assert scalar(root_conn, "SELECT balance FROM accounts WHERE account_id = %s", (AARAV,)) == 19900
    post(c, f"/analyst/alerts/{new_payee}/review", f"/analyst/alerts/{new_payee}", decision="FALSE_ALARM")
    assert scalar(root_conn, "SELECT balance FROM accounts WHERE account_id = %s", (KABIR,)) == 15975
    withdrawal = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = 'seed-drain-1'")
    switch(c, "aarav@example.com")
    assert "Stopped: our team did not allow this payment." in text_of(c.get(f"/transfers/{withdrawal}"))
    assert "Your wallet is frozen. Contact support." in send(c, PRIYA_NO, "100").text

    # 5. Vikram requests the unfreeze; no Approve button for him, a forged POST
    #    is refused; Sneha approves and the wallet is active again
    switch(c, "analyst@example.com")
    post(c, "/requests", f"/analyst/accounts/{AARAV}", change_type="UNFREEZE_WALLET",
         target_id=AARAV, reason="Aarav confirmed the withdrawal was his")
    unfreeze = scalar(root_conn, "SELECT approval_id FROM approval_requests WHERE change_type = 'UNFREEZE_WALLET'")
    assert 'value="APPROVE"' not in c.get("/approvals").text
    forged = post(c, f"/approvals/{unfreeze}", "/approvals", decision="APPROVE")
    assert "A different person must decide your request." in forged.text
    switch(c, "analyst2@example.com")
    post(c, f"/approvals/{unfreeze}", "/approvals", decision="APPROVE")
    assert scalar(root_conn, "SELECT status FROM accounts WHERE account_id = %s", (AARAV,)) == "ACTIVE"

    # 6. Sneha approves the waiting reversal and the velocity rule change
    post(c, "/approvals/1", "/approvals", decision="APPROVE")
    post(c, "/approvals/2", "/approvals", decision="APPROVE")
    original = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE idempotency_key = 'seed-vel-4'")
    reversal = scalar(root_conn, "SELECT transfer_id FROM transfers WHERE reverses_transfer_id = %s",
                      (original,))
    assert scalar(root_conn, "SELECT count_threshold FROM fraud_rules WHERE rule_code = 'VELOCITY'") == 4
    for email in ("rohan@example.com", "aarav@example.com"):
        switch(c, email)
        assert f'(undoes <a href="/transfers/{original}">' in c.get("/statement").text
    assert f'href="/transfers/{reversal}"' in c.get(f"/transfers/{original}").text
    assert f'href="/transfers/{original}"' in c.get(f"/transfers/{reversal}").text

    # 7. Meera's audit log: the freeze, the review, the unfreeze, the rule change
    switch(c, "admin@example.com")
    rows = re.findall(r'<tr class="audit-row">(.*?)</tr>', c.get("/admin/audit").text, re.S)

    def logged(who, *words):
        return any(who in row and all(word in row for word in words) for row in rows)

    assert logged("Vikram Rao", "accounts", "FROZEN")
    assert logged("Vikram Rao", "fraud_alerts", "CONFIRMED_FRAUD")
    assert logged("Vikram Rao", "fraud_alerts", "FALSE_ALARM")
    assert logged("Sneha Kulkarni", "accounts", "ACTIVE")
    assert logged("Sneha Kulkarni", "fraud_rules", "count_threshold")

    # 9. The ledger check passes after all of it
    assert c.get("/analyst/ledger-check").text.count(">PASS<") == 5
