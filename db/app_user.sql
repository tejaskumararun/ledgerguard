-- =============================================================================
-- LedgerGuard: least-privilege database login for the web app
--
-- Run as root AFTER schema.sql:   mysql -u root -p -e "source db/app_user.sql"
-- Before running, replace change-this-password (2 places) with your own
-- password, and put the same value in .env as LG_DB_PASSWORD.
--
-- What this buys you: even if the web app had an SQL-injection bug, its login
-- could not write balances, transfers, ledger rows, alerts, limits, policies
-- or approvals directly, could not delete history, and could not change a
-- role, a rule or a policy on its own. Money moves only through sp_transfer;
-- sensitive changes go through sp_request_change and sp_decide_change, which
-- need two different people. Procedures and triggers run with their
-- creator's rights (SQL SECURITY DEFINER), so they still work.
--
-- The script rebuilds the role and the login from scratch, so no grant from an
-- earlier version survives (MySQL keeps grants even when a database is
-- dropped). Re-run it after every schema.sql reload.
--
-- Works on MySQL 8.0+ (roles). On XAMPP/MariaDB, use root for local
-- development instead, or adapt the SET DEFAULT ROLE line.
-- =============================================================================
USE ledgerguard;

DROP USER IF EXISTS 'ledgerguard_app'@'localhost', 'ledgerguard_app'@'127.0.0.1';
DROP ROLE IF EXISTS 'ledgerguard_app_role';
CREATE ROLE 'ledgerguard_app_role';

-- Read everything (tables and views)
GRANT SELECT ON * TO 'ledgerguard_app_role';

-- Registration and profile edits. No role column: new users are customers,
-- and promotions go through CHANGE_ROLE approvals.
GRANT INSERT (full_name, email, phone, password_hash),
      UPDATE (full_name, email, phone, password_hash, is_active)
   ON users TO 'ledgerguard_app_role';

-- Opening a wallet. No balance or status column: freezing goes through
-- sp_freeze_wallet, unfreezing through an approval.
GRANT INSERT (account_no, user_id) ON accounts TO 'ledgerguard_app_role';

-- Saved payees can be added, renamed and removed. No added_at column: the
-- database stamps it, so nobody can backdate a payee to dodge the new-payee cap.
GRANT INSERT (user_id, payee_account_id, nickname), DELETE, UPDATE (nickname)
   ON payees TO 'ledgerguard_app_role';

-- The procedures are the only way to change money, limits, rules and policies
GRANT EXECUTE ON PROCEDURE sp_transfer          TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_set_limit         TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_freeze_wallet     TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_request_change    TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_decide_change     TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_review_alert      TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_account_statement TO 'ledgerguard_app_role';
GRANT EXECUTE ON PROCEDURE sp_verify_ledger     TO 'ledgerguard_app_role';

-- The login itself. 'localhost' covers socket connections, '127.0.0.1' covers TCP.
CREATE USER 'ledgerguard_app'@'localhost' IDENTIFIED BY 'change-this-password';
CREATE USER 'ledgerguard_app'@'127.0.0.1' IDENTIFIED BY 'change-this-password';
GRANT 'ledgerguard_app_role' TO 'ledgerguard_app'@'localhost', 'ledgerguard_app'@'127.0.0.1';
SET DEFAULT ROLE 'ledgerguard_app_role' TO 'ledgerguard_app'@'localhost', 'ledgerguard_app'@'127.0.0.1';
