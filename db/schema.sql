-- =============================================================================
-- LedgerGuard: core database schema
-- 11 tables, 2 views, 16 triggers, 9 stored procedures
--
-- Target:  MySQL 9.7 LTS or 8.4 LTS (any MySQL 8.0.16+ works). InnoDB, utf8mb4.
-- Tested:  MySQL 8.0.46 and MariaDB 10.11, September 2026.
-- Load:    mysql -u root -p -e "source db/schema.sql"   (or open it in MySQL Workbench)
--          The DELIMITER lines need the mysql client or Workbench; Python drivers
--          cannot run this file directly.
--
-- WARNING: this script DROPS and recreates the ledgerguard database.
--
-- Conventions
--   * Money is DECIMAL(14,2) in rupees. Never FLOAT.
--   * Custom errors use SQLSTATE '45000' with MYSQL_ERRNO 5000-5099 (see docs/SPEC.md).
--   * The app sets the session variable @app_user_id to the logged-in user's id
--     on every request; audit triggers record it as the actor (NULL = system).
--   * Call procedures with autocommit ON. Procedures that write manage their own
--     transaction (START TRANSACTION ... COMMIT) and roll back on any error.
-- =============================================================================

DROP DATABASE IF EXISTS ledgerguard;
CREATE DATABASE ledgerguard CHARACTER SET utf8mb4;
USE ledgerguard;

-- -----------------------------------------------------------------------------
-- 1. users: every person who can log in (customers, fraud analysts, admins)
-- -----------------------------------------------------------------------------
CREATE TABLE users (
  user_id        INT UNSIGNED NOT NULL AUTO_INCREMENT,
  full_name      VARCHAR(100) NOT NULL,
  email          VARCHAR(255) NOT NULL,
  phone          VARCHAR(15)  NOT NULL,
  password_hash  VARCHAR(255) NOT NULL,             -- Argon2id PHC string, never the password
  role           ENUM('CUSTOMER','ANALYST','ADMIN') NOT NULL DEFAULT 'CUSTOMER',
  is_active      BOOLEAN      NOT NULL DEFAULT TRUE, -- FALSE = cannot log in
  created_at     DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (user_id),
  UNIQUE KEY uq_users_email (email),
  UNIQUE KEY uq_users_phone (phone),
  CONSTRAINT chk_users_phone CHECK (phone REGEXP '^[0-9]{10,15}$'),
  CONSTRAINT chk_users_email CHECK (email LIKE '%_@_%._%')
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 2. accounts: customer wallets plus two house accounts. SYSTEM stands in for
--    the outside bank: deposits come from it and withdrawals go to it, so it
--    goes negative by exactly the money that came in. FEES collects fees.
--    balance is a CACHE of SUM(ledger_entries.amount), kept in step by a
--    trigger and checked by sp_verify_ledger (deliberate redundancy).
-- -----------------------------------------------------------------------------
CREATE TABLE accounts (
  account_id    INT UNSIGNED NOT NULL AUTO_INCREMENT,
  account_no    CHAR(10)     NOT NULL,              -- public 10-digit wallet number
  user_id       INT UNSIGNED NULL,                  -- NULL only for the house accounts
  account_type  ENUM('WALLET','SYSTEM','FEES') NOT NULL DEFAULT 'WALLET',
  status        ENUM('ACTIVE','FROZEN') NOT NULL DEFAULT 'ACTIVE',
  balance       DECIMAL(14,2) NOT NULL DEFAULT 0.00,
  created_at    DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (account_id),
  UNIQUE KEY uq_accounts_account_no (account_no),
  UNIQUE KEY uq_accounts_user (user_id),            -- one wallet per user (1:1)
  CONSTRAINT fk_accounts_user FOREIGN KEY (user_id) REFERENCES users (user_id),
  CONSTRAINT chk_accounts_owner CHECK (
    (account_type = 'WALLET' AND user_id IS NOT NULL) OR
    (account_type <> 'WALLET' AND user_id IS NULL)),
  CONSTRAINT chk_accounts_balance CHECK (account_type = 'SYSTEM' OR balance >= 0),
  CONSTRAINT chk_accounts_no CHECK (account_no REGEXP '^[0-9]{10}$')
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 3. wallet_limits: a wallet's own spending limits (the multivalued attribute
--    "limits" of ACCOUNT). A wallet with no row uses the default from policies.
--    Lowering a limit applies at once; a raise waits in pending_* until
--    pending_from, so a thief who takes over a wallet cannot raise the limit
--    and drain it straight away. The newest request always wins.
-- -----------------------------------------------------------------------------
CREATE TABLE wallet_limits (
  account_id      INT UNSIGNED  NOT NULL,
  limit_type      ENUM('PER_TRANSFER','DAILY') NOT NULL,
  current_amount  DECIMAL(14,2) NOT NULL,
  pending_amount  DECIMAL(14,2) NULL,               -- a requested raise, not yet in force
  pending_from    DATETIME(6)   NULL,               -- when the raise takes effect
  PRIMARY KEY (account_id, limit_type),
  CONSTRAINT fk_limits_account FOREIGN KEY (account_id) REFERENCES accounts (account_id),
  CONSTRAINT chk_limits_current CHECK (current_amount > 0),
  CONSTRAINT chk_limits_pending CHECK (
    (pending_amount IS NULL AND pending_from IS NULL) OR
    (pending_amount IS NOT NULL AND pending_from IS NOT NULL AND pending_amount > 0))
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 4. payees: wallets a user has saved (M:N between users and accounts)
-- -----------------------------------------------------------------------------
CREATE TABLE payees (
  user_id           INT UNSIGNED NOT NULL,
  payee_account_id  INT UNSIGNED NOT NULL,
  nickname          VARCHAR(50)  NOT NULL,
  added_at          DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (user_id, payee_account_id),
  UNIQUE KEY uq_payees_nickname (user_id, nickname),
  KEY idx_payees_account (payee_account_id),
  CONSTRAINT fk_payees_user    FOREIGN KEY (user_id)          REFERENCES users (user_id),
  CONSTRAINT fk_payees_account FOREIGN KEY (payee_account_id) REFERENCES accounts (account_id)
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 5. transfers: one row per money movement a customer asked for (the business
--    event). Append-only. Written only by sp_transfer and, for reversals, by
--    sp_decide_change. The transfer type (deposit, payment, withdrawal,
--    reversal) is NOT stored: it follows from the account types and
--    reverses_transfer_id, so storing it would be a transitive dependency.
--    The status (completed, on hold, rejected) is not stored either: a payment
--    with a HIGH fraud alert is HELD, which means it has no ledger lines yet.
--    Releasing it adds them; confirming fraud means it never gets any.
--    A reversal is a new transfer that points at the payment it undoes; the
--    UNIQUE key means a payment can be reversed at most once.
-- -----------------------------------------------------------------------------
CREATE TABLE transfers (
  transfer_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  idempotency_key      VARCHAR(64)   NOT NULL,      -- unique per payment request
  from_account_id      INT UNSIGNED  NOT NULL,
  to_account_id        INT UNSIGNED  NOT NULL,
  amount               DECIMAL(14,2) NOT NULL,      -- what the receiver gets
  fee                  DECIMAL(14,2) NOT NULL DEFAULT 0.00,  -- charged to the sender on top
  reverses_transfer_id BIGINT UNSIGNED NULL,        -- set only on reversals
  note                 VARCHAR(140)  NULL,
  created_at           DATETIME(6)   NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (transfer_id),
  UNIQUE KEY uq_transfers_idempotency (idempotency_key),
  UNIQUE KEY uq_transfers_reverses (reverses_transfer_id),
  KEY idx_transfers_from_time (from_account_id, created_at),  -- velocity, spike, daily limit
  KEY idx_transfers_to_time   (to_account_id, created_at),
  KEY idx_transfers_pair      (from_account_id, to_account_id), -- new-payee rule and cooling
  CONSTRAINT fk_transfers_from     FOREIGN KEY (from_account_id)      REFERENCES accounts (account_id),
  CONSTRAINT fk_transfers_to       FOREIGN KEY (to_account_id)        REFERENCES accounts (account_id),
  CONSTRAINT fk_transfers_reverses FOREIGN KEY (reverses_transfer_id) REFERENCES transfers (transfer_id),
  CONSTRAINT chk_transfers_amount   CHECK (amount > 0),
  CONSTRAINT chk_transfers_fee      CHECK (fee >= 0 AND (reverses_transfer_id IS NULL OR fee = 0)),
  CONSTRAINT chk_transfers_accounts CHECK (from_account_id <> to_account_id)
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 6. ledger_entries: weak entity owned by transfers. Every transfer has a
--    DEBIT line (money out, negative) and a CREDIT line (money in, positive),
--    plus a third CREDIT line to the FEES account when a fee is charged:
--        line 1  DEBIT   sender     -(amount + fee)
--        line 2  CREDIT  receiver   +amount
--        line 3  CREDIT  FEES       +fee         (only when fee > 0)
--    Every transfer's lines, and so the whole table, sum to zero. Append-only.
--    A held payment has no lines until an analyst releases it.
--    The side (DEBIT or CREDIT) is NOT stored: the sign of amount already says
--    it, so a stored side would depend on amount, a non-key attribute, and
--    break BCNF. sp_account_statement shows it as a computed column.
-- -----------------------------------------------------------------------------
CREATE TABLE ledger_entries (
  transfer_id  BIGINT UNSIGNED  NOT NULL,
  line_no      TINYINT UNSIGNED NOT NULL,           -- partial key
  account_id   INT UNSIGNED  NOT NULL,
  amount       DECIMAL(14,2) NOT NULL,              -- signed: DEBIT < 0 < CREDIT
  PRIMARY KEY (transfer_id, line_no),
  UNIQUE KEY uq_ledger_account_transfer (account_id, transfer_id), -- statements; an account appears once per transfer
  CONSTRAINT fk_ledger_transfer FOREIGN KEY (transfer_id) REFERENCES transfers (transfer_id),
  CONSTRAINT fk_ledger_account  FOREIGN KEY (account_id)  REFERENCES accounts (account_id),
  CONSTRAINT chk_ledger_line   CHECK (line_no BETWEEN 1 AND 9),
  CONSTRAINT chk_ledger_amount CHECK (amount <> 0)
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 7. fraud_rules: the five rules and their thresholds. The rule logic lives in
--    sp_evaluate_fraud_rules; this table holds the numbers. Changes need a
--    second person's approval (approval_requests). severity decides what an
--    alert does: a HIGH alert holds the payment until an analyst decides.
-- -----------------------------------------------------------------------------
CREATE TABLE fraud_rules (
  rule_id           SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  rule_code         VARCHAR(30)  NOT NULL,
  rule_name         VARCHAR(80)  NOT NULL,
  description       VARCHAR(255) NOT NULL,
  severity          ENUM('LOW','MEDIUM','HIGH') NOT NULL,
  amount_threshold  DECIMAL(14,2) NULL,             -- rupees
  count_threshold   INT UNSIGNED  NULL,             -- number of transfers
  window_minutes    INT UNSIGNED  NULL,             -- look-back window
  factor            DECIMAL(6,2)  NULL,             -- multiple of average, or share of balance
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,
  PRIMARY KEY (rule_id),
  UNIQUE KEY uq_fraud_rules_code (rule_code),
  CONSTRAINT chk_rules_amount CHECK (amount_threshold IS NULL OR amount_threshold >= 0),
  CONSTRAINT chk_rules_count  CHECK (count_threshold  IS NULL OR count_threshold >= 1),
  CONSTRAINT chk_rules_window CHECK (window_minutes   IS NULL OR window_minutes  >= 1),
  CONSTRAINT chk_rules_factor CHECK (factor           IS NULL OR factor > 0),
  -- each rule must have the parameters its logic reads
  CONSTRAINT chk_rules_params CHECK (
    (rule_code = 'VELOCITY'        AND count_threshold IS NOT NULL AND window_minutes IS NOT NULL) OR
    (rule_code = 'AMOUNT_SPIKE'    AND amount_threshold IS NOT NULL AND count_threshold IS NOT NULL
                                   AND window_minutes IS NOT NULL AND factor IS NOT NULL) OR
    (rule_code = 'NEW_PAYEE_LARGE' AND amount_threshold IS NOT NULL) OR
    (rule_code = 'BALANCE_DRAIN'   AND amount_threshold IS NOT NULL AND factor IS NOT NULL AND factor <= 1) OR
    (rule_code = 'REPEATED_ALERTS' AND count_threshold IS NOT NULL AND window_minutes IS NOT NULL))
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 8. fraud_alerts: one row each time a rule flags a transfer, plus the
--    analyst's decision. severity is copied from the rule when the alert fires,
--    so later edits to the rule do not rewrite history.
-- -----------------------------------------------------------------------------
CREATE TABLE fraud_alerts (
  alert_id     BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT,
  transfer_id  BIGINT UNSIGNED  NOT NULL,
  rule_id      SMALLINT UNSIGNED NOT NULL,
  severity     ENUM('LOW','MEDIUM','HIGH') NOT NULL,
  details      VARCHAR(255) NOT NULL,               -- human-readable reason
  status       ENUM('OPEN','CONFIRMED_FRAUD','FALSE_ALARM') NOT NULL DEFAULT 'OPEN',
  reviewed_by  INT UNSIGNED NULL,
  reviewed_at  DATETIME(6)  NULL,
  review_note  VARCHAR(255) NULL,
  created_at   DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (alert_id),
  UNIQUE KEY uq_alerts_transfer_rule (transfer_id, rule_id), -- one alert per rule per transfer
  KEY idx_alerts_status_time (status, created_at),            -- analyst queue
  KEY idx_alerts_rule (rule_id),
  KEY idx_alerts_reviewer (reviewed_by),
  CONSTRAINT fk_alerts_transfer FOREIGN KEY (transfer_id) REFERENCES transfers (transfer_id),
  CONSTRAINT fk_alerts_rule     FOREIGN KEY (rule_id)     REFERENCES fraud_rules (rule_id),
  CONSTRAINT fk_alerts_reviewer FOREIGN KEY (reviewed_by) REFERENCES users (user_id),
  CONSTRAINT chk_alerts_review CHECK (
    (status = 'OPEN'  AND reviewed_by IS NULL     AND reviewed_at IS NULL) OR
    (status <> 'OPEN' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 9. policies: system-wide settings for limits, cooling and fees. Business
--    rules as data, not code. Changes need an admin's approval.
-- -----------------------------------------------------------------------------
CREATE TABLE policies (
  policy_id     SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  policy_code   VARCHAR(40)   NOT NULL,
  policy_value  DECIMAL(14,2) NOT NULL,
  unit          ENUM('RUPEES','PERCENT','HOURS') NOT NULL,
  description   VARCHAR(255)  NOT NULL,
  PRIMARY KEY (policy_id),
  UNIQUE KEY uq_policies_code (policy_code),
  CONSTRAINT chk_policies_code CHECK (policy_code IN (
    'DEFAULT_PER_TRANSFER_LIMIT', 'DEFAULT_DAILY_LIMIT', 'LIMIT_RAISE_DELAY_HOURS',
    'NEW_PAYEE_COOLING_HOURS', 'NEW_PAYEE_COOLING_CAP',
    'WITHDRAWAL_FEE_PERCENT', 'WITHDRAWAL_FEE_MIN', 'WITHDRAWAL_FEE_MAX')),
  CONSTRAINT chk_policies_value CHECK (policy_value >= 0 AND (unit <> 'PERCENT' OR policy_value <= 100))
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 10. approval_requests: maker-checker. Sensitive changes are requested by one
--     analyst or admin and applied only when a different one approves.
--     The CHECK chk_approvals_four_eyes makes self-approval impossible even
--     for code that bypasses the procedures. Decided requests cannot change.
-- -----------------------------------------------------------------------------
CREATE TABLE approval_requests (
  approval_id    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  change_type    ENUM('UNFREEZE_WALLET','REVERSE_TRANSFER','UPDATE_RULE','UPDATE_POLICY','CHANGE_ROLE') NOT NULL,
  target_id      BIGINT UNSIGNED NOT NULL,          -- the account, transfer, rule, policy or user
  field_name     VARCHAR(30)  NULL,                 -- UPDATE_RULE and UPDATE_POLICY only
  new_value      VARCHAR(255) NULL,                 -- UPDATE_* and CHANGE_ROLE only
  reason         VARCHAR(255) NOT NULL,
  status         ENUM('PENDING','APPROVED','REJECTED') NOT NULL DEFAULT 'PENDING',
  requested_by   INT UNSIGNED NOT NULL,
  requested_at   DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  decided_by     INT UNSIGNED NULL,
  decided_at     DATETIME(6)  NULL,
  decision_note  VARCHAR(255) NULL,
  PRIMARY KEY (approval_id),
  KEY idx_approvals_status_time (status, requested_at),       -- the approvals queue
  KEY idx_approvals_target (change_type, target_id),
  KEY idx_approvals_requested_by (requested_by),
  KEY idx_approvals_decided_by (decided_by),
  CONSTRAINT fk_approvals_requested_by FOREIGN KEY (requested_by) REFERENCES users (user_id),
  CONSTRAINT fk_approvals_decided_by   FOREIGN KEY (decided_by)   REFERENCES users (user_id),
  CONSTRAINT chk_approvals_decision CHECK (
    (status = 'PENDING'  AND decided_by IS NULL     AND decided_at IS NULL) OR
    (status <> 'PENDING' AND decided_by IS NOT NULL AND decided_at IS NOT NULL)),
  CONSTRAINT chk_approvals_four_eyes CHECK (decided_by IS NULL OR decided_by <> requested_by),
  CONSTRAINT chk_approvals_fields CHECK (
    (change_type IN ('UPDATE_RULE','UPDATE_POLICY') AND field_name IS NOT NULL AND new_value IS NOT NULL) OR
    (change_type = 'CHANGE_ROLE' AND field_name IS NULL AND new_value IS NOT NULL) OR
    (change_type IN ('UNFREEZE_WALLET','REVERSE_TRANSFER') AND field_name IS NULL AND new_value IS NULL))
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- 11. audit_log: one row per changed column on sensitive tables. Append-only.
--     One row per column (rather than a JSON blob) keeps it in first normal form.
-- -----------------------------------------------------------------------------
CREATE TABLE audit_log (
  audit_id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  table_name     VARCHAR(30)  NOT NULL,
  record_id      BIGINT UNSIGNED NOT NULL,          -- primary key of the changed row
  column_name    VARCHAR(30)  NOT NULL,
  old_value      VARCHAR(255) NULL,
  new_value      VARCHAR(255) NULL,
  actor_user_id  INT UNSIGNED NULL,                 -- from @app_user_id; NULL = system
  created_at     DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (audit_id),
  KEY idx_audit_record (table_name, record_id),
  KEY idx_audit_actor (actor_user_id),
  CONSTRAINT fk_audit_actor FOREIGN KEY (actor_user_id) REFERENCES users (user_id),
  CONSTRAINT chk_audit_table CHECK (table_name IN
    ('accounts','users','fraud_rules','fraud_alerts','wallet_limits','policies'))
) ENGINE=InnoDB;

-- -----------------------------------------------------------------------------
-- View: transfers with their derived type, derived status and both parties'
-- details. status is the one definition of a held payment:
--   COMPLETED  it has ledger lines (line 1 exists)
--   REJECTED   no lines, and an analyst confirmed fraud on one of its alerts
--   HELD       no lines yet: a HIGH alert is waiting for an analyst
-- Both are LEFT JOINs rather than subqueries in the SELECT list, so MySQL can
-- still merge the view into the query that uses it instead of building it
-- whole. fx joins only the first confirmed alert, so a payment with two
-- confirmed alerts still gives one row.
-- -----------------------------------------------------------------------------
CREATE VIEW v_transfer_details AS
SELECT t.transfer_id,
       t.created_at,
       CASE WHEN t.reverses_transfer_id IS NOT NULL THEN 'REVERSAL'
            WHEN fa.account_type = 'SYSTEM'         THEN 'DEPOSIT'
            WHEN ta.account_type = 'SYSTEM'         THEN 'WITHDRAWAL'
            ELSE 'PAYMENT' END                       AS transfer_type,
       t.from_account_id,
       fa.account_no                                 AS from_account_no,
       COALESCE(fu.full_name, 'External bank')       AS from_name,
       t.to_account_id,
       ta.account_no                                 AS to_account_no,
       COALESCE(tu.full_name, 'External bank')       AS to_name,
       t.amount,
       t.fee,
       t.reverses_transfer_id,
       t.note,
       t.idempotency_key,
       CASE WHEN le.transfer_id IS NOT NULL THEN 'COMPLETED'
            WHEN fx.alert_id IS NOT NULL    THEN 'REJECTED'
            ELSE 'HELD' END                          AS status
  FROM transfers t
  JOIN accounts fa ON fa.account_id = t.from_account_id
  JOIN accounts ta ON ta.account_id = t.to_account_id
  LEFT JOIN users fu ON fu.user_id = fa.user_id
  LEFT JOIN users tu ON tu.user_id = ta.user_id
  LEFT JOIN ledger_entries le ON le.transfer_id = t.transfer_id AND le.line_no = 1
  LEFT JOIN fraud_alerts fx
         ON fx.alert_id = (SELECT MIN(x.alert_id) FROM fraud_alerts x
                            WHERE x.transfer_id = t.transfer_id
                              AND x.status = 'CONFIRMED_FRAUD');

-- -----------------------------------------------------------------------------
-- View: the limits in force right now for every wallet, with any pending raise.
-- A raise whose pending_from has passed is already in force.
-- -----------------------------------------------------------------------------
CREATE VIEW v_effective_limits AS
SELECT a.account_id,
       lt.limit_type,
       CASE WHEN wl.pending_from IS NOT NULL AND wl.pending_from <= NOW(6)
            THEN wl.pending_amount
            ELSE COALESCE(wl.current_amount, p.policy_value) END            AS effective_amount,
       CASE WHEN wl.pending_from > NOW(6) THEN wl.pending_amount END        AS pending_amount,
       CASE WHEN wl.pending_from > NOW(6) THEN wl.pending_from END          AS pending_from,
       (wl.account_id IS NULL)                                              AS is_default
  FROM accounts a
  CROSS JOIN (SELECT 'PER_TRANSFER' AS limit_type UNION ALL SELECT 'DAILY') AS lt
  JOIN policies p ON p.policy_code = CONCAT('DEFAULT_', lt.limit_type, '_LIMIT')
  LEFT JOIN wallet_limits wl ON wl.account_id = a.account_id AND wl.limit_type = lt.limit_type
 WHERE a.account_type = 'WALLET';


DELIMITER //

-- =============================================================================
-- STORED PROCEDURES (9)
-- =============================================================================

-- -----------------------------------------------------------------------------
-- sp_evaluate_fraud_rules: checks one new transfer against every active rule
-- and inserts alerts. Called by trigger trg_transfers_after_insert, inside the
-- transfer's own transaction, so it must not start or end a transaction, must
-- not return a result set, and cannot use dynamic SQL (MySQL forbids these in
-- code run from a trigger). The balance it reads is the balance BEFORE this
-- transfer, because the ledger rows are inserted after the transfer row, less
-- any money already held for review. sp_transfer reads the alerts afterwards:
-- a HIGH one holds the payment.
-- Every attempt counts towards velocity and spikes, held or not, but only a
-- completed payment makes a recipient "known" to the new-payee rule.
-- Reversals are corrections, not customer behaviour: they are never checked
-- and never counted.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_evaluate_fraud_rules(IN p_transfer_id BIGINT UNSIGNED)
proc: BEGIN
  DECLARE v_from       INT UNSIGNED;
  DECLARE v_to         INT UNSIGNED;
  DECLARE v_amount     DECIMAL(14,2);
  DECLARE v_created    DATETIME(6);
  DECLARE v_reverses   BIGINT UNSIGNED;
  DECLARE v_from_type  VARCHAR(10);
  DECLARE v_to_type    VARCHAR(10);
  DECLARE v_balance    DECIMAL(14,2);
  DECLARE v_held       DECIMAL(14,2);
  DECLARE v_rule_id    SMALLINT UNSIGNED;
  DECLARE v_severity   VARCHAR(10);
  DECLARE v_amount_thr DECIMAL(14,2);
  DECLARE v_count_thr  INT UNSIGNED;
  DECLARE v_window     INT UNSIGNED;
  DECLARE v_factor     DECIMAL(6,2);
  DECLARE v_count      INT UNSIGNED;
  DECLARE v_avg        DECIMAL(14,2);
  -- a SELECT ... INTO that finds no row just leaves the variable NULL
  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;

  SELECT t.from_account_id, t.to_account_id, t.amount, t.created_at, t.reverses_transfer_id,
         fa.account_type, ta.account_type, fa.balance
    INTO v_from, v_to, v_amount, v_created, v_reverses, v_from_type, v_to_type, v_balance
    FROM transfers t
    JOIN accounts fa ON fa.account_id = t.from_account_id
    JOIN accounts ta ON ta.account_id = t.to_account_id
   WHERE t.transfer_id = p_transfer_id;

  -- Only money leaving a customer wallet is checked: payments and withdrawals.
  IF v_from_type IS NULL OR v_from_type <> 'WALLET' OR v_reverses IS NOT NULL THEN
    LEAVE proc;
  END IF;

  -- Money held for review is still in the wallet but already spoken for.
  -- Earlier transfers only: this one has no ledger lines yet either.
  SELECT COALESCE(SUM(amount + fee), 0) INTO v_held
    FROM v_transfer_details
   WHERE from_account_id = v_from AND status = 'HELD' AND transfer_id < p_transfer_id;
  SET v_balance = v_balance - v_held;

  -- Rule 1, VELOCITY: count_threshold or more outgoing transfers within
  -- window_minutes. At most one velocity alert per wallet per window.
  SET v_rule_id = NULL;
  SELECT rule_id, severity, count_threshold, window_minutes
    INTO v_rule_id, v_severity, v_count_thr, v_window
    FROM fraud_rules WHERE rule_code = 'VELOCITY' AND is_active;
  IF v_rule_id IS NOT NULL THEN
    SELECT COUNT(*) INTO v_count
      FROM transfers
     WHERE from_account_id = v_from
       AND reverses_transfer_id IS NULL
       AND created_at > v_created - INTERVAL v_window MINUTE
       AND transfer_id <= p_transfer_id;
    IF v_count >= v_count_thr AND NOT EXISTS (
         SELECT 1
           FROM fraud_alerts a
           JOIN transfers t ON t.transfer_id = a.transfer_id
          WHERE a.rule_id = v_rule_id
            AND t.from_account_id = v_from
            AND t.created_at > v_created - INTERVAL v_window MINUTE) THEN
      INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
      VALUES (p_transfer_id, v_rule_id, v_severity,
              CONCAT(v_count, ' outgoing transfers within ', v_window, ' minutes'));
    END IF;
  END IF;

  -- Rule 2, AMOUNT_SPIKE: amount >= factor x the wallet's average outgoing
  -- amount over window_minutes, given at least count_threshold earlier
  -- transfers in that window, and amount >= amount_threshold.
  SET v_rule_id = NULL;
  SELECT rule_id, severity, amount_threshold, count_threshold, window_minutes, factor
    INTO v_rule_id, v_severity, v_amount_thr, v_count_thr, v_window, v_factor
    FROM fraud_rules WHERE rule_code = 'AMOUNT_SPIKE' AND is_active;
  IF v_rule_id IS NOT NULL AND v_amount >= v_amount_thr THEN
    SELECT COUNT(*), AVG(amount) INTO v_count, v_avg
      FROM transfers
     WHERE from_account_id = v_from
       AND reverses_transfer_id IS NULL
       AND created_at > v_created - INTERVAL v_window MINUTE
       AND transfer_id < p_transfer_id;
    IF v_count >= v_count_thr AND v_avg > 0 AND v_amount >= v_factor * v_avg THEN
      INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
      VALUES (p_transfer_id, v_rule_id, v_severity,
              CONCAT('Amount is ', ROUND(v_amount / v_avg, 1), 'x the average of Rs ',
                     FORMAT(v_avg, 2), ' over the last ', v_count, ' transfers'));
    END IF;
  END IF;

  -- Rule 3, NEW_PAYEE_LARGE: no completed payment to this wallet yet, and
  -- amount >= amount_threshold. A payment still on hold, or rejected, does not
  -- make the recipient known. Withdrawals to the bank are not payees.
  SET v_rule_id = NULL;
  SELECT rule_id, severity, amount_threshold
    INTO v_rule_id, v_severity, v_amount_thr
    FROM fraud_rules WHERE rule_code = 'NEW_PAYEE_LARGE' AND is_active;
  IF v_rule_id IS NOT NULL AND v_to_type = 'WALLET' AND v_amount >= v_amount_thr THEN
    SELECT COUNT(*) INTO v_count
      FROM transfers t
      JOIN ledger_entries le ON le.transfer_id = t.transfer_id AND le.line_no = 1
     WHERE t.from_account_id = v_from AND t.to_account_id = v_to
       AND t.reverses_transfer_id IS NULL
       AND t.transfer_id < p_transfer_id;
    IF v_count = 0 THEN
      INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
      VALUES (p_transfer_id, v_rule_id, v_severity,
              CONCAT('First payment to this recipient: Rs ', FORMAT(v_amount, 2)));
    END IF;
  END IF;

  -- Rule 4, BALANCE_DRAIN: amount >= factor x the balance available before the
  -- transfer, and amount >= amount_threshold.
  SET v_rule_id = NULL;
  SELECT rule_id, severity, amount_threshold, factor
    INTO v_rule_id, v_severity, v_amount_thr, v_factor
    FROM fraud_rules WHERE rule_code = 'BALANCE_DRAIN' AND is_active;
  IF v_rule_id IS NOT NULL AND v_amount >= v_amount_thr AND v_balance > 0
     AND v_amount >= v_factor * v_balance THEN
    INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
    VALUES (p_transfer_id, v_rule_id, v_severity,
            CONCAT('Takes ', ROUND(100 * v_amount / v_balance), '% of the ',
                   IF(v_held > 0, 'available ', ''), 'balance of Rs ', FORMAT(v_balance, 2)));
  END IF;

  -- Rule 5, REPEATED_ALERTS: this transfer broke a rule, and count_threshold
  -- or more DIFFERENT rules have now flagged this wallet within
  -- window_minutes. False alarms do not count. It runs last, so it sees the
  -- alerts rules 1 to 4 just raised for this transfer.
  SET v_rule_id = NULL;
  SELECT rule_id, severity, count_threshold, window_minutes
    INTO v_rule_id, v_severity, v_count_thr, v_window
    FROM fraud_rules WHERE rule_code = 'REPEATED_ALERTS' AND is_active;
  IF v_rule_id IS NOT NULL THEN
    SELECT COUNT(*) INTO v_count FROM fraud_alerts WHERE transfer_id = p_transfer_id;
    IF v_count > 0 THEN
      SELECT COUNT(DISTINCT a.rule_id) INTO v_count
        FROM fraud_alerts a
        JOIN transfers t ON t.transfer_id = a.transfer_id
       WHERE t.from_account_id = v_from
         AND a.rule_id <> v_rule_id
         AND a.status <> 'FALSE_ALARM'
         AND t.created_at > v_created - INTERVAL v_window MINUTE
         AND t.transfer_id <= p_transfer_id;
      IF v_count >= v_count_thr THEN
        INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
        VALUES (p_transfer_id, v_rule_id, v_severity,
                CONCAT(v_count, ' different rules flagged this wallet within ',
                       v_window, ' minutes'));
      END IF;
    END IF;
  END IF;
END proc //

-- -----------------------------------------------------------------------------
-- sp_transfer: the ONLY way customers move money. Deposits come from the
-- SYSTEM account, withdrawals go to it, payments go wallet to wallet.
--   * One ACID transaction: the transfer row and all its ledger lines commit
--     together or not at all.
--   * Locks every account involved in ascending account_id order (sender,
--     receiver and, for a withdrawal, the FEES account), so transfers cannot
--     deadlock each other.
--   * READ COMMITTED: every plain read after the locks (including the fraud
--     rules in the trigger) sees the latest committed data.
--   * Idempotent: repeating a request with the same key returns the original
--     transfer (p_result = 'REPLAYED') instead of paying twice.
--   * Money leaving a wallet must fit the wallet's per-transfer and daily
--     limits and, for a recipient first paid or saved in the last 24 hours,
--     the new-payee cap. Withdrawals pay a fee set in policies.
--   * A transfer that raises a HIGH fraud alert is HELD (p_result = 'HELD'):
--     its row and alerts commit, but no ledger lines, so no money moves until
--     an analyst releases it (sp_review_alert). Held money stays in the
--     sender's wallet but is reserved: the funds check uses the balance minus
--     the sender's held payments.
-- Errors (SQLSTATE 45000): 5000 bad key, 5001 bad amount, 5002 same account,
-- 5003 account not found, 5004 sender frozen, 5005 receiver frozen,
-- 5006 insufficient funds, 5007 key reused for a different transfer,
-- 5008 house account used directly, 5030 per-transfer limit,
-- 5031 daily limit, 5032 new-payee cap.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_transfer(
  IN  p_idempotency_key VARCHAR(64),
  IN  p_from_account_id INT UNSIGNED,
  IN  p_to_account_id   INT UNSIGNED,
  IN  p_amount          DECIMAL(14,2),
  IN  p_note            VARCHAR(140),
  OUT p_transfer_id     BIGINT UNSIGNED,
  OUT p_result          VARCHAR(10)
)
proc: BEGIN
  DECLARE v_now           DATETIME(6);
  DECLARE v_fees_account  INT UNSIGNED;
  DECLARE v_locked        INT;
  DECLARE v_from_type     VARCHAR(10);
  DECLARE v_from_status   VARCHAR(10);
  DECLARE v_from_balance  DECIMAL(14,2);
  DECLARE v_from_owner    INT UNSIGNED;
  DECLARE v_to_type       VARCHAR(10);
  DECLARE v_to_status     VARCHAR(10);
  DECLARE v_existing_id   BIGINT UNSIGNED;
  DECLARE v_existing_from INT UNSIGNED;
  DECLARE v_existing_to   INT UNSIGNED;
  DECLARE v_existing_amt  DECIMAL(14,2);
  DECLARE v_fee           DECIMAL(14,2) DEFAULT 0.00;
  DECLARE v_limit         DECIMAL(14,2);
  DECLARE v_sent          DECIMAL(14,2);
  DECLARE v_cool_hours    INT;
  DECLARE v_cool_cap      DECIMAL(14,2);
  DECLARE v_first_paid    DATETIME(6);
  DECLARE v_saved_at      DATETIME(6);
  DECLARE v_since         DATETIME(6);
  DECLARE v_held          DECIMAL(14,2);
  DECLARE v_high          INT;
  DECLARE v_msg           VARCHAR(200);

  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_transfer_id = NULL, p_result = NULL;

  -- 1. Checks that need no locks
  IF p_idempotency_key IS NULL OR CHAR_LENGTH(p_idempotency_key) < 8 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'A request key of at least 8 characters is required', MYSQL_ERRNO = 5000;
  END IF;
  IF p_amount IS NULL OR p_amount <= 0 THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Amount must be greater than zero', MYSQL_ERRNO = 5001;
  END IF;
  IF p_from_account_id IS NULL OR p_to_account_id IS NULL OR p_from_account_id = p_to_account_id THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Choose two different accounts', MYSQL_ERRNO = 5002;
  END IF;

  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;
  SET v_now = NOW(6);

  -- 2. Account types never change, so they can be read before locking.
  --    A withdrawal also credits the FEES account, which joins the lock set.
  SELECT account_type INTO v_from_type FROM accounts WHERE account_id = p_from_account_id;
  SELECT account_type INTO v_to_type   FROM accounts WHERE account_id = p_to_account_id;
  IF v_from_type = 'WALLET' AND v_to_type = 'SYSTEM' THEN
    SELECT account_id INTO v_fees_account FROM accounts WHERE account_type = 'FEES';
  END IF;

  -- 3. Lock every account involved. One locking read that walks the primary
  --    key takes the row locks in ascending account_id order. FORCE INDEX
  --    matters: on a small table the optimizer would otherwise scan the
  --    uq_accounts_user index and lock in user_id order instead.
  SELECT COUNT(*) INTO v_locked
    FROM accounts FORCE INDEX (PRIMARY)
   WHERE account_id IN (p_from_account_id, p_to_account_id, v_fees_account)
     FOR UPDATE;

  SELECT status, balance, user_id INTO v_from_status, v_from_balance, v_from_owner
    FROM accounts WHERE account_id = p_from_account_id;
  SELECT status INTO v_to_status
    FROM accounts WHERE account_id = p_to_account_id;

  -- 4. Idempotency, checked before balance, status and limits so a retry of a
  --    transfer that already went through is answered, not refused
  SELECT transfer_id, from_account_id, to_account_id, amount
    INTO v_existing_id, v_existing_from, v_existing_to, v_existing_amt
    FROM transfers WHERE idempotency_key = p_idempotency_key;
  IF v_existing_id IS NOT NULL THEN
    IF v_existing_from = p_from_account_id AND v_existing_to = p_to_account_id
       AND v_existing_amt = p_amount THEN
      COMMIT;
      SET p_transfer_id = v_existing_id, p_result = 'REPLAYED';
      LEAVE proc;
    END IF;
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'This request key was already used for a different transfer', MYSQL_ERRNO = 5007;
  END IF;

  -- 5. Business checks, made while holding the locks
  IF v_from_type IS NULL OR v_to_type IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Account not found', MYSQL_ERRNO = 5003;
  END IF;
  IF v_from_type = 'FEES' OR v_to_type = 'FEES' OR (v_from_type <> 'WALLET' AND v_to_type <> 'WALLET') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'House accounts cannot be used directly', MYSQL_ERRNO = 5008;
  END IF;
  IF v_from_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The sending wallet is frozen', MYSQL_ERRNO = 5004;
  END IF;
  IF v_to_status <> 'ACTIVE' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The receiving wallet is frozen', MYSQL_ERRNO = 5005;
  END IF;

  -- 6. Money leaving a customer wallet: fee, limits, new-payee cap, funds
  IF v_from_type = 'WALLET' THEN
    IF v_to_type = 'SYSTEM' THEN
      SELECT LEAST(mx.policy_value, GREATEST(mn.policy_value, ROUND(p_amount * pc.policy_value / 100, 2)))
        INTO v_fee
        FROM policies pc, policies mn, policies mx
       WHERE pc.policy_code = 'WITHDRAWAL_FEE_PERCENT'
         AND mn.policy_code = 'WITHDRAWAL_FEE_MIN'
         AND mx.policy_code = 'WITHDRAWAL_FEE_MAX';
    END IF;

    SELECT effective_amount INTO v_limit
      FROM v_effective_limits
     WHERE account_id = p_from_account_id AND limit_type = 'PER_TRANSFER';
    IF p_amount > v_limit THEN
      SET v_msg = CONCAT('Above your per-transfer limit of Rs ', FORMAT(v_limit, 2));
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5030;
    END IF;

    SELECT effective_amount INTO v_limit
      FROM v_effective_limits
     WHERE account_id = p_from_account_id AND limit_type = 'DAILY';
    SELECT COALESCE(SUM(amount), 0) INTO v_sent
      FROM transfers
     WHERE from_account_id = p_from_account_id
       AND reverses_transfer_id IS NULL
       AND created_at > v_now - INTERVAL 24 HOUR;
    IF v_sent + p_amount > v_limit THEN
      SET v_msg = CONCAT('Over your daily limit of Rs ', FORMAT(v_limit, 2), ': Rs ',
                         FORMAT(GREATEST(v_limit - v_sent, 0), 2), ' left in the last 24 hours');
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5031;
    END IF;

    -- New-payee cooling: the clock starts at the first completed payment to
    -- this wallet or when it was saved as a payee, whichever came first. A
    -- payment on hold or rejected does not start it, but does count towards
    -- the cap below.
    IF v_to_type = 'WALLET' THEN
      SELECT MIN(t.created_at) INTO v_first_paid
        FROM transfers t
        JOIN ledger_entries le ON le.transfer_id = t.transfer_id AND le.line_no = 1
       WHERE t.from_account_id = p_from_account_id AND t.to_account_id = p_to_account_id
         AND t.reverses_transfer_id IS NULL;
      SELECT added_at INTO v_saved_at
        FROM payees
       WHERE user_id = v_from_owner AND payee_account_id = p_to_account_id;
      SET v_since = LEAST(COALESCE(v_first_paid, v_now), COALESCE(v_saved_at, v_now));
      SELECT CAST(policy_value AS SIGNED) INTO v_cool_hours
        FROM policies WHERE policy_code = 'NEW_PAYEE_COOLING_HOURS';
      SELECT policy_value INTO v_cool_cap
        FROM policies WHERE policy_code = 'NEW_PAYEE_COOLING_CAP';
      IF v_now < v_since + INTERVAL v_cool_hours HOUR THEN
        SELECT COALESCE(SUM(amount), 0) INTO v_sent
          FROM transfers
         WHERE from_account_id = p_from_account_id AND to_account_id = p_to_account_id
           AND reverses_transfer_id IS NULL
           AND created_at >= v_since;
        IF v_sent + p_amount > v_cool_cap THEN
          SET v_msg = CONCAT('New recipient: at most Rs ', FORMAT(v_cool_cap, 2), ' in the first ',
                             v_cool_hours, ' hours (Rs ', FORMAT(GREATEST(v_cool_cap - v_sent, 0), 2),
                             ' left)');
          SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5032;
        END IF;
      END IF;
    END IF;

    -- Money held for review is still in the wallet but already spoken for.
    -- A release for this sender needs the same wallet lock, so this is exact.
    SELECT COALESCE(SUM(amount + fee), 0) INTO v_held
      FROM v_transfer_details
     WHERE from_account_id = p_from_account_id AND status = 'HELD';
    IF v_from_balance - v_held < p_amount + v_fee THEN
      IF v_fee > 0 THEN
        SET v_msg = CONCAT('Insufficient funds for the amount plus the Rs ', FORMAT(v_fee, 2), ' fee');
      ELSE
        SET v_msg = 'Insufficient funds';
      END IF;
      IF v_held > 0 THEN
        SET v_msg = CONCAT(v_msg, ' (Rs ', FORMAT(v_held, 2), ' is on hold)');
      END IF;
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5006;
    END IF;
  END IF;

  -- 7. Record the transfer (its trigger runs the fraud rules)
  INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount, fee, note)
  VALUES (p_idempotency_key, p_from_account_id, p_to_account_id, p_amount, v_fee, p_note);
  SET p_transfer_id = LAST_INSERT_ID();

  -- 8. A HIGH alert holds the payment: commit the transfer row and its alerts
  --    but no ledger lines, so no money moves until an analyst decides
  SELECT COUNT(*) INTO v_high
    FROM fraud_alerts WHERE transfer_id = p_transfer_id AND severity = 'HIGH';
  IF v_high > 0 THEN
    COMMIT;
    SET p_result = 'HELD';
    LEAVE proc;
  END IF;

  -- 9. Otherwise the ledger lines (their trigger updates the cached balances)
  INSERT INTO ledger_entries (transfer_id, line_no, account_id, amount)
  VALUES (p_transfer_id, 1, p_from_account_id, -(p_amount + v_fee)),   -- DEBIT
         (p_transfer_id, 2, p_to_account_id,    p_amount);             -- CREDIT
  IF v_fee > 0 THEN
    INSERT INTO ledger_entries (transfer_id, line_no, account_id, amount)
    VALUES (p_transfer_id, 3, v_fees_account, v_fee);                  -- CREDIT
  END IF;

  COMMIT;
  SET p_result = 'CREATED';
END proc //

-- -----------------------------------------------------------------------------
-- sp_set_limit: a wallet owner changes a per-transfer or daily limit. Lowering
-- applies at once and cancels any pending raise; raising waits for
-- LIMIT_RAISE_DELAY_HOURS. p_effective_from says when the new value applies.
-- Errors: 5003 wallet not found, 5033 invalid limit, 5041 not the owner.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_set_limit(
  IN  p_account_id      INT UNSIGNED,
  IN  p_actor_id        INT UNSIGNED,
  IN  p_limit_type      VARCHAR(20),       -- 'PER_TRANSFER' or 'DAILY'
  IN  p_amount          DECIMAL(14,2),
  OUT p_effective_from  DATETIME(6)
)
BEGIN
  DECLARE v_owner      INT UNSIGNED;
  DECLARE v_type       VARCHAR(10);
  DECLARE v_now        DATETIME(6);
  DECLARE v_default    DECIMAL(14,2);
  DECLARE v_current    DECIMAL(14,2);
  DECLARE v_pending    DECIMAL(14,2);
  DECLARE v_pend_from  DATETIME(6);
  DECLARE v_effective  DECIMAL(14,2);
  DECLARE v_delay      INT;

  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_effective_from = NULL;
  IF p_limit_type IS NULL OR p_limit_type NOT IN ('PER_TRANSFER', 'DAILY') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Limit type must be PER_TRANSFER or DAILY', MYSQL_ERRNO = 5033;
  END IF;
  IF p_amount IS NULL OR p_amount <= 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'A limit must be greater than zero', MYSQL_ERRNO = 5033;
  END IF;

  SELECT user_id, account_type INTO v_owner, v_type FROM accounts WHERE account_id = p_account_id;
  IF v_type IS NULL OR v_type <> 'WALLET' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Wallet not found', MYSQL_ERRNO = 5003;
  END IF;
  IF p_actor_id IS NULL OR NOT (v_owner <=> p_actor_id) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Only the wallet owner can change its limits', MYSQL_ERRNO = 5041;
  END IF;

  SET @app_user_id = p_actor_id;          -- the audit trigger reads this
  START TRANSACTION;
  SET v_now = NOW(6);

  -- The first change starts from the default, so the audit log shows old and new values
  SELECT policy_value INTO v_default
    FROM policies WHERE policy_code = CONCAT('DEFAULT_', p_limit_type, '_LIMIT');
  INSERT INTO wallet_limits (account_id, limit_type, current_amount)
  VALUES (p_account_id, p_limit_type, v_default)
  ON DUPLICATE KEY UPDATE account_id = account_id;

  SELECT current_amount, pending_amount, pending_from
    INTO v_current, v_pending, v_pend_from
    FROM wallet_limits
   WHERE account_id = p_account_id AND limit_type = p_limit_type
     FOR UPDATE;
  SET v_effective = IF(v_pend_from IS NOT NULL AND v_pend_from <= v_now, v_pending, v_current);

  IF p_amount <= v_effective THEN
    UPDATE wallet_limits
       SET current_amount = p_amount, pending_amount = NULL, pending_from = NULL
     WHERE account_id = p_account_id AND limit_type = p_limit_type;
    SET p_effective_from = v_now;
  ELSE
    SELECT CAST(policy_value AS SIGNED) INTO v_delay
      FROM policies WHERE policy_code = 'LIMIT_RAISE_DELAY_HOURS';
    SET p_effective_from = v_now + INTERVAL v_delay HOUR;
    UPDATE wallet_limits
       SET current_amount = v_effective, pending_amount = p_amount, pending_from = p_effective_from
     WHERE account_id = p_account_id AND limit_type = p_limit_type;
  END IF;

  COMMIT;
END //

-- -----------------------------------------------------------------------------
-- sp_freeze_wallet: freezing is instant and needs one person, the owner ("I
-- lost my phone") or any analyst or admin. Unfreezing needs two people:
-- see UNFREEZE_WALLET in sp_request_change.
-- Errors: 5003 wallet not found, 5041 not allowed.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_freeze_wallet(
  IN p_account_id INT UNSIGNED,
  IN p_actor_id   INT UNSIGNED
)
BEGIN
  DECLARE v_owner  INT UNSIGNED;
  DECLARE v_type   VARCHAR(10);
  DECLARE v_role   VARCHAR(10);

  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SELECT user_id, account_type INTO v_owner, v_type FROM accounts WHERE account_id = p_account_id;
  IF v_type IS NULL OR v_type <> 'WALLET' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Wallet not found', MYSQL_ERRNO = 5003;
  END IF;
  SELECT role INTO v_role FROM users WHERE user_id = p_actor_id AND is_active;
  IF v_role IS NULL OR NOT (v_role IN ('ANALYST', 'ADMIN') OR v_owner <=> p_actor_id) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Only the owner, an analyst or an admin can freeze this wallet', MYSQL_ERRNO = 5041;
  END IF;

  SET @app_user_id = p_actor_id;
  UPDATE accounts SET status = 'FROZEN' WHERE account_id = p_account_id AND status = 'ACTIVE';
END //

-- -----------------------------------------------------------------------------
-- sp_request_change: the "maker" step. An analyst or admin asks for a
-- sensitive change; nothing happens until a different analyst or admin
-- approves it with sp_decide_change.
--   UNFREEZE_WALLET   target = account_id
--   REVERSE_TRANSFER  target = transfer_id of a wallet-to-wallet payment
--   UPDATE_RULE       target = rule_id,   field_name = the threshold, new_value
--   UPDATE_POLICY     target = policy_id, field_name = 'policy_value', new_value
--   CHANGE_ROLE       target = user_id,   new_value = the new role
-- Errors: 5040 invalid request, 5041 not allowed, 5045 reversal not allowed,
-- 5047 target not found, 5048 invalid value, 5049 wallet not frozen.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_request_change(
  IN  p_actor_id     INT UNSIGNED,
  IN  p_change_type  VARCHAR(20),
  IN  p_target_id    BIGINT UNSIGNED,
  IN  p_field_name   VARCHAR(30),
  IN  p_new_value    VARCHAR(255),
  IN  p_reason       VARCHAR(255),
  OUT p_approval_id  BIGINT UNSIGNED
)
BEGIN
  DECLARE v_role      VARCHAR(10);
  DECLARE v_found     INT DEFAULT 0;
  DECLARE v_status    VARCHAR(10);
  DECLARE v_acct_type VARCHAR(10);
  DECLARE v_ft        VARCHAR(10);
  DECLARE v_tt        VARCHAR(10);
  DECLARE v_reverses  BIGINT UNSIGNED;
  DECLARE v_old_role  VARCHAR(10);

  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_approval_id = NULL;

  SELECT role INTO v_role FROM users WHERE user_id = p_actor_id AND is_active;
  IF v_role IS NULL OR v_role NOT IN ('ANALYST', 'ADMIN') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Only an active analyst or admin can request changes', MYSQL_ERRNO = 5041;
  END IF;
  IF p_reason IS NULL OR CHAR_LENGTH(TRIM(p_reason)) = 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Give a reason for the change', MYSQL_ERRNO = 5040;
  END IF;

  IF p_change_type = 'UNFREEZE_WALLET' THEN
    SELECT account_type, status INTO v_acct_type, v_status FROM accounts WHERE account_id = p_target_id;
    IF v_acct_type IS NULL OR v_acct_type <> 'WALLET' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Wallet not found', MYSQL_ERRNO = 5047;
    END IF;
    IF v_status <> 'FROZEN' THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'That wallet is not frozen', MYSQL_ERRNO = 5049;
    END IF;
    SET p_field_name = NULL, p_new_value = NULL;

  ELSEIF p_change_type = 'REVERSE_TRANSFER' THEN
    SELECT fa.account_type, ta.account_type, t.reverses_transfer_id
      INTO v_ft, v_tt, v_reverses
      FROM transfers t
      JOIN accounts fa ON fa.account_id = t.from_account_id
      JOIN accounts ta ON ta.account_id = t.to_account_id
     WHERE t.transfer_id = p_target_id;
    IF v_ft IS NULL THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Transfer not found', MYSQL_ERRNO = 5047;
    END IF;
    IF v_ft <> 'WALLET' OR v_tt <> 'WALLET' OR v_reverses IS NOT NULL THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Only a wallet-to-wallet payment can be reversed', MYSQL_ERRNO = 5045;
    END IF;
    -- A payment on hold or rejected moved no money: there is nothing to undo
    SELECT COUNT(*) INTO v_found FROM ledger_entries WHERE transfer_id = p_target_id;
    IF v_found = 0 THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'This payment never went through, so there is nothing to reverse',
            MYSQL_ERRNO = 5045;
    END IF;
    -- SELECT ... INTO is a plain read. IF EXISTS (SELECT ...) would be run by
    -- InnoDB as a locking read inside a procedure, and its shared locks on
    -- approval_requests could deadlock with sp_decide_change.
    SELECT COUNT(*) INTO v_found FROM transfers WHERE reverses_transfer_id = p_target_id;
    IF v_found > 0 THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'This payment has already been reversed', MYSQL_ERRNO = 5045;
    END IF;
    SELECT COUNT(*) INTO v_found
      FROM approval_requests
     WHERE change_type = 'REVERSE_TRANSFER' AND target_id = p_target_id AND status = 'PENDING';
    IF v_found > 0 THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'A reversal of this payment is already waiting for approval', MYSQL_ERRNO = 5045;
    END IF;
    SET p_field_name = NULL, p_new_value = NULL;

  ELSEIF p_change_type = 'UPDATE_RULE' THEN
    SELECT COUNT(*) INTO v_found FROM fraud_rules WHERE rule_id = p_target_id;
    IF v_found = 0 THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Rule not found', MYSQL_ERRNO = 5047;
    END IF;
    IF NOT (
         (p_field_name = 'severity'         AND p_new_value IN ('LOW', 'MEDIUM', 'HIGH')) OR
         (p_field_name = 'is_active'        AND p_new_value IN ('0', '1')) OR
         (p_field_name IN ('count_threshold', 'window_minutes') AND p_new_value REGEXP '^[0-9]+$') OR
         (p_field_name IN ('amount_threshold', 'factor') AND p_new_value REGEXP '^[0-9]+([.][0-9]{1,2})?$')
       ) OR p_field_name IS NULL OR p_new_value IS NULL THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Choose a rule setting and a valid new value', MYSQL_ERRNO = 5048;
    END IF;

  ELSEIF p_change_type = 'UPDATE_POLICY' THEN
    SELECT COUNT(*) INTO v_found FROM policies WHERE policy_id = p_target_id;
    IF v_found = 0 THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Policy not found', MYSQL_ERRNO = 5047;
    END IF;
    SET p_field_name = 'policy_value';
    IF p_new_value IS NULL OR NOT (p_new_value REGEXP '^[0-9]+([.][0-9]{1,2})?$') THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'A policy value must be a number with at most 2 decimals', MYSQL_ERRNO = 5048;
    END IF;

  ELSEIF p_change_type = 'CHANGE_ROLE' THEN
    SELECT role INTO v_old_role FROM users WHERE user_id = p_target_id;
    IF v_old_role IS NULL THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'User not found', MYSQL_ERRNO = 5047;
    END IF;
    IF p_target_id = p_actor_id THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'You cannot change your own role', MYSQL_ERRNO = 5041;
    END IF;
    IF p_new_value IS NULL OR p_new_value NOT IN ('CUSTOMER', 'ANALYST', 'ADMIN')
       OR p_new_value = v_old_role THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Choose a different role: CUSTOMER, ANALYST or ADMIN', MYSQL_ERRNO = 5048;
    END IF;
    SET p_field_name = NULL;

  ELSE
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Unknown change type', MYSQL_ERRNO = 5040;
  END IF;

  INSERT INTO approval_requests (change_type, target_id, field_name, new_value, reason, requested_by)
  VALUES (p_change_type, p_target_id, p_field_name, p_new_value, TRIM(p_reason), p_actor_id);
  SET p_approval_id = LAST_INSERT_ID();
END //

-- -----------------------------------------------------------------------------
-- sp_decide_change: the "checker" step. A different analyst or admin approves
-- or rejects a pending request; approval applies the change in the same
-- transaction. Role and policy changes need an admin to approve. A reversal
-- is a new transfer from the receiver back to the sender, allowed even when
-- either wallet is frozen, and refused if the receiver no longer holds the
-- money. p_result_id returns the reversal's transfer_id.
-- Errors: 5040 invalid decision, 5041 not allowed, 5042 request not found,
-- 5043 already decided, 5044 own request, 5045 reversal not allowed,
-- 5046 receiver lacks the money, 5048 invalid value, 5049 wallet not frozen.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_decide_change(
  IN  p_approval_id  BIGINT UNSIGNED,
  IN  p_checker_id   INT UNSIGNED,
  IN  p_decision     VARCHAR(10),        -- 'APPROVE' or 'REJECT'
  IN  p_note         VARCHAR(255),
  OUT p_result_id    BIGINT UNSIGNED
)
BEGIN
  DECLARE v_role          VARCHAR(10);
  DECLARE v_type          VARCHAR(20);
  DECLARE v_target        BIGINT UNSIGNED;
  DECLARE v_field         VARCHAR(30);
  DECLARE v_new           VARCHAR(255);
  DECLARE v_status        VARCHAR(10);
  DECLARE v_requested_by  INT UNSIGNED;
  DECLARE v_orig_from     INT UNSIGNED;
  DECLARE v_orig_to       INT UNSIGNED;
  DECLARE v_amount        DECIMAL(14,2);
  DECLARE v_reverses      BIGINT UNSIGNED;
  DECLARE v_ft            VARCHAR(10);
  DECLARE v_tt            VARCHAR(10);
  DECLARE v_locked        INT;
  DECLARE v_balance       DECIMAL(14,2);
  DECLARE v_held          DECIMAL(14,2);
  DECLARE v_fee_min       DECIMAL(14,2);
  DECLARE v_fee_max       DECIMAL(14,2);
  DECLARE v_msg           VARCHAR(200);

  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_result_id = NULL;
  IF p_decision IS NULL OR p_decision NOT IN ('APPROVE', 'REJECT') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Decision must be APPROVE or REJECT', MYSQL_ERRNO = 5040;
  END IF;
  SELECT role INTO v_role FROM users WHERE user_id = p_checker_id AND is_active;
  IF v_role IS NULL OR v_role NOT IN ('ANALYST', 'ADMIN') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Only an active analyst or admin can decide requests', MYSQL_ERRNO = 5041;
  END IF;

  SET @app_user_id = p_checker_id;        -- the audit triggers read this
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;

  SELECT change_type, target_id, field_name, new_value, status, requested_by
    INTO v_type, v_target, v_field, v_new, v_status, v_requested_by
    FROM approval_requests WHERE approval_id = p_approval_id
     FOR UPDATE;
  IF v_status IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Request not found', MYSQL_ERRNO = 5042;
  END IF;
  IF v_status <> 'PENDING' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'This request has already been decided', MYSQL_ERRNO = 5043;
  END IF;
  IF v_requested_by = p_checker_id THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'A different person must decide your request', MYSQL_ERRNO = 5044;
  END IF;

  IF p_decision = 'APPROVE' THEN
    IF v_type IN ('UPDATE_POLICY', 'CHANGE_ROLE') AND v_role <> 'ADMIN' THEN
      SIGNAL SQLSTATE '45000'
        SET MESSAGE_TEXT = 'Only an admin can approve this change', MYSQL_ERRNO = 5041;
    END IF;

    IF v_type = 'UNFREEZE_WALLET' THEN
      UPDATE accounts SET status = 'ACTIVE' WHERE account_id = v_target AND status = 'FROZEN';
      IF ROW_COUNT() = 0 THEN
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'That wallet is no longer frozen', MYSQL_ERRNO = 5049;
      END IF;

    ELSEIF v_type = 'REVERSE_TRANSFER' THEN
      SELECT t.from_account_id, t.to_account_id, t.amount, t.reverses_transfer_id,
             fa.account_type, ta.account_type
        INTO v_orig_from, v_orig_to, v_amount, v_reverses, v_ft, v_tt
        FROM transfers t
        JOIN accounts fa ON fa.account_id = t.from_account_id
        JOIN accounts ta ON ta.account_id = t.to_account_id
       WHERE t.transfer_id = v_target;
      IF v_ft IS NULL OR v_ft <> 'WALLET' OR v_tt <> 'WALLET' OR v_reverses IS NOT NULL THEN
        SIGNAL SQLSTATE '45000'
          SET MESSAGE_TEXT = 'This payment can no longer be reversed', MYSQL_ERRNO = 5045;
      END IF;

      -- lock both wallets in ascending account_id order, as sp_transfer does
      SELECT COUNT(*) INTO v_locked
        FROM accounts FORCE INDEX (PRIMARY)
       WHERE account_id IN (v_orig_from, v_orig_to) FOR UPDATE;
      -- checked while holding the locks, so two approvals of the same payment
      -- cannot both get past it (the UNIQUE key would stop the second anyway)
      SELECT COUNT(*) INTO v_locked FROM transfers WHERE reverses_transfer_id = v_target;
      IF v_locked > 0 THEN
        SIGNAL SQLSTATE '45000'
          SET MESSAGE_TEXT = 'This payment can no longer be reversed', MYSQL_ERRNO = 5045;
      END IF;
      SELECT COUNT(*) INTO v_locked FROM ledger_entries WHERE transfer_id = v_target;
      IF v_locked = 0 THEN
        SIGNAL SQLSTATE '45000'
          SET MESSAGE_TEXT = 'This payment never went through, so there is nothing to reverse',
              MYSQL_ERRNO = 5045;
      END IF;
      -- the receiver's own held payments are spoken for, as in sp_transfer
      SELECT balance INTO v_balance FROM accounts WHERE account_id = v_orig_to;
      SELECT COALESCE(SUM(amount + fee), 0) INTO v_held
        FROM v_transfer_details
       WHERE from_account_id = v_orig_to AND status = 'HELD';
      IF v_balance - v_held < v_amount THEN
        SET v_msg = CONCAT('The receiving wallet holds only Rs ', FORMAT(v_balance - v_held, 2),
                           IF(v_held > 0, CONCAT(' after Rs ', FORMAT(v_held, 2), ' on hold'), ''),
                           ', not enough to reverse Rs ', FORMAT(v_amount, 2));
        SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5046;
      END IF;

      INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount,
                             fee, reverses_transfer_id, note)
      VALUES (CONCAT('reversal-', v_target), v_orig_to, v_orig_from, v_amount,
              0.00, v_target, CONCAT('Reversal of transfer ', v_target));
      SET p_result_id = LAST_INSERT_ID();
      INSERT INTO ledger_entries (transfer_id, line_no, account_id, amount)
      VALUES (p_result_id, 1, v_orig_to,   -v_amount),                -- DEBIT
             (p_result_id, 2, v_orig_from,  v_amount);                -- CREDIT

    ELSEIF v_type = 'UPDATE_RULE' THEN
      -- static SQL only: each setting is written by its own expression
      UPDATE fraud_rules
         SET severity         = IF(v_field = 'severity', v_new, severity),
             amount_threshold = IF(v_field = 'amount_threshold', CAST(v_new AS DECIMAL(14,2)), amount_threshold),
             count_threshold  = IF(v_field = 'count_threshold', CAST(v_new AS UNSIGNED), count_threshold),
             window_minutes   = IF(v_field = 'window_minutes', CAST(v_new AS UNSIGNED), window_minutes),
             factor           = IF(v_field = 'factor', CAST(v_new AS DECIMAL(6,2)), factor),
             is_active        = IF(v_field = 'is_active', v_new = '1', is_active)
       WHERE rule_id = v_target;

    ELSEIF v_type = 'UPDATE_POLICY' THEN
      UPDATE policies SET policy_value = CAST(v_new AS DECIMAL(14,2)) WHERE policy_id = v_target;
      SELECT policy_value INTO v_fee_min FROM policies WHERE policy_code = 'WITHDRAWAL_FEE_MIN';
      SELECT policy_value INTO v_fee_max FROM policies WHERE policy_code = 'WITHDRAWAL_FEE_MAX';
      IF v_fee_min > v_fee_max THEN
        SIGNAL SQLSTATE '45000'
          SET MESSAGE_TEXT = 'The minimum fee cannot be above the maximum fee', MYSQL_ERRNO = 5048;
      END IF;

    ELSEIF v_type = 'CHANGE_ROLE' THEN
      UPDATE users SET role = v_new WHERE user_id = v_target;
    END IF;
  END IF;

  UPDATE approval_requests
     SET status        = IF(p_decision = 'APPROVE', 'APPROVED', 'REJECTED'),
         decided_by    = p_checker_id,
         decided_at    = CURRENT_TIMESTAMP(6),
         decision_note = p_note
   WHERE approval_id = p_approval_id;

  COMMIT;
END //

-- -----------------------------------------------------------------------------
-- sp_review_alert: an analyst's decision on an open alert. Audit triggers log
-- every change with the reviewer as the actor.
--   * Confirming fraud freezes the sending wallet in the same transaction. If
--     the payment was on hold, it is now rejected: it never gets ledger lines.
--   * A false alarm on the last open alert of a held payment releases it: its
--     ledger lines are written now, exactly as sp_transfer would have, so the
--     money moves in this transaction. Refused while either wallet is frozen.
-- Errors: 5020 alert not found, 5021 already reviewed, 5022 reviewer not
-- allowed, 5023 invalid decision, 5024 held payment and a frozen wallet.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_review_alert(
  IN p_alert_id    BIGINT UNSIGNED,
  IN p_reviewer_id INT UNSIGNED,
  IN p_decision    VARCHAR(20),       -- 'CONFIRMED_FRAUD' or 'FALSE_ALARM'
  IN p_note        VARCHAR(255)
)
BEGIN
  DECLARE v_role         VARCHAR(10);
  DECLARE v_status       VARCHAR(20);
  DECLARE v_transfer_id  BIGINT UNSIGNED;
  DECLARE v_sender       INT UNSIGNED;
  DECLARE v_receiver     INT UNSIGNED;
  DECLARE v_amount       DECIMAL(14,2);
  DECLARE v_fee          DECIMAL(14,2);
  DECLARE v_fees_account INT UNSIGNED;
  DECLARE v_locked       INT;
  DECLARE v_lines        INT;
  DECLARE v_open         INT;
  DECLARE v_confirmed    INT;
  DECLARE v_frozen       INT;

  DECLARE CONTINUE HANDLER FOR NOT FOUND BEGIN END;
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  IF p_decision IS NULL OR p_decision NOT IN ('CONFIRMED_FRAUD', 'FALSE_ALARM') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Decision must be CONFIRMED_FRAUD or FALSE_ALARM', MYSQL_ERRNO = 5023;
  END IF;

  SELECT role INTO v_role FROM users WHERE user_id = p_reviewer_id AND is_active;
  IF v_role IS NULL OR v_role NOT IN ('ANALYST', 'ADMIN') THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Only an active analyst or admin can review alerts', MYSQL_ERRNO = 5022;
  END IF;

  SET @app_user_id = p_reviewer_id;       -- the audit triggers read this
  -- READ COMMITTED: the reads after the locks must see a decision another
  -- analyst committed while this one waited (see the release below)
  SET TRANSACTION ISOLATION LEVEL READ COMMITTED;
  START TRANSACTION;

  -- The payment's parties and amounts never change, so a plain read is enough
  SELECT t.transfer_id, t.from_account_id, t.to_account_id, t.amount, t.fee
    INTO v_transfer_id, v_sender, v_receiver, v_amount, v_fee
    FROM fraud_alerts a JOIN transfers t ON t.transfer_id = a.transfer_id
   WHERE a.alert_id = p_alert_id;
  IF v_sender IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Alert not found', MYSQL_ERRNO = 5020;
  END IF;
  IF v_fee > 0 THEN
    SELECT account_id INTO v_fees_account FROM accounts WHERE account_type = 'FEES';
  END IF;

  -- Lock every account a release could touch in ascending account_id order
  -- (one locking read on the primary key, as in sp_transfer), then the alert.
  -- sp_transfer's fraud rules read alerts while holding wallet locks, so
  -- wallets first and alerts second in both, or they could deadlock.
  SELECT COUNT(*) INTO v_locked
    FROM accounts FORCE INDEX (PRIMARY)
   WHERE account_id IN (v_sender, v_receiver, v_fees_account)
     FOR UPDATE;

  SELECT status INTO v_status FROM fraud_alerts WHERE alert_id = p_alert_id FOR UPDATE;
  IF v_status <> 'OPEN' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'This alert has already been reviewed', MYSQL_ERRNO = 5021;
  END IF;

  UPDATE fraud_alerts
     SET status = p_decision, reviewed_by = p_reviewer_id,
         reviewed_at = CURRENT_TIMESTAMP(6), review_note = p_note
   WHERE alert_id = p_alert_id;

  IF p_decision = 'CONFIRMED_FRAUD' THEN
    UPDATE accounts SET status = 'FROZEN'
     WHERE account_id = v_sender AND account_type = 'WALLET' AND status = 'ACTIVE';
  ELSE
    -- Release a held payment once none of its alerts is open and none was
    -- confirmed. Two analysts clearing its two alerts at once both need the
    -- wallet locks above, so they take turns, and the second one sees the
    -- first one's decision here and does the release.
    SELECT COUNT(*) INTO v_lines FROM ledger_entries WHERE transfer_id = v_transfer_id;
    SELECT COALESCE(SUM(status = 'OPEN'), 0), COALESCE(SUM(status = 'CONFIRMED_FRAUD'), 0)
      INTO v_open, v_confirmed
      FROM fraud_alerts WHERE transfer_id = v_transfer_id;
    IF v_lines = 0 AND v_open = 0 AND v_confirmed = 0 THEN
      SELECT COUNT(*) INTO v_frozen
        FROM accounts WHERE account_id IN (v_sender, v_receiver) AND status = 'FROZEN';
      IF v_frozen > 0 THEN
        SIGNAL SQLSTATE '45000'
          SET MESSAGE_TEXT = 'This payment stays on hold while a wallet is frozen: unfreeze it first, or confirm fraud',
              MYSQL_ERRNO = 5024;
      END IF;
      INSERT INTO ledger_entries (transfer_id, line_no, account_id, amount)
      VALUES (v_transfer_id, 1, v_sender,   -(v_amount + v_fee)),       -- DEBIT
             (v_transfer_id, 2, v_receiver,  v_amount);                 -- CREDIT
      IF v_fee > 0 THEN
        INSERT INTO ledger_entries (transfer_id, line_no, account_id, amount)
        VALUES (v_transfer_id, 3, v_fees_account, v_fee);               -- CREDIT
      END IF;
    END IF;
  END IF;

  COMMIT;
END //

-- -----------------------------------------------------------------------------
-- sp_account_statement: an account's ledger lines between two dates
-- (inclusive) with a running balance, computed with a window function.
-- For a withdrawal the amount includes the fee, shown separately in fee.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_account_statement(
  IN p_account_id INT UNSIGNED,
  IN p_from_date  DATE,
  IN p_to_date    DATE
)
BEGIN
  DECLARE v_opening DECIMAL(14,2);

  SELECT COALESCE(SUM(le.amount), 0) INTO v_opening
    FROM ledger_entries le
    JOIN transfers t ON t.transfer_id = le.transfer_id
   WHERE le.account_id = p_account_id
     AND t.created_at < p_from_date;

  SELECT le.transfer_id,
         d.created_at,
         d.transfer_type,
         IF(le.amount < 0, 'DEBIT', 'CREDIT')                                           AS entry_side,
         IF(le.amount < 0, d.to_account_no, d.from_account_no)                          AS counterparty_account_no,
         IF(le.amount < 0, d.to_name,       d.from_name)                                AS counterparty_name,
         d.note,
         CASE WHEN le.line_no = 1 THEN d.fee ELSE 0.00 END                              AS fee,
         d.reverses_transfer_id,
         le.amount,
         v_opening + SUM(le.amount) OVER (ORDER BY le.transfer_id) AS running_balance
    FROM ledger_entries le
    JOIN v_transfer_details d ON d.transfer_id = le.transfer_id
   WHERE le.account_id = p_account_id
     AND d.created_at >= p_from_date
     AND d.created_at <  p_to_date + INTERVAL 1 DAY
   ORDER BY le.transfer_id;
END //

-- -----------------------------------------------------------------------------
-- sp_verify_ledger: the ledger health check. Every row should say PASS.
-- A payment with no ledger lines is fine only if a HIGH alert held it.
-- -----------------------------------------------------------------------------
CREATE PROCEDURE sp_verify_ledger()
BEGIN
  SELECT 'All ledger entries sum to zero' AS check_name,
         COALESCE(SUM(amount), 0)         AS measured,
         IF(COALESCE(SUM(amount), 0) = 0, 'PASS', 'FAIL') AS result
    FROM ledger_entries
  UNION ALL
  SELECT 'Transfers whose ledger lines do not match them',
         COUNT(*), IF(COUNT(*) = 0, 'PASS', 'FAIL')
    FROM (SELECT t.transfer_id
            FROM transfers t
            LEFT JOIN ledger_entries le ON le.transfer_id = t.transfer_id
            LEFT JOIN accounts la ON la.account_id = le.account_id
           WHERE le.transfer_id IS NOT NULL      -- lines to check, or no lines and
              OR NOT EXISTS (SELECT 1 FROM fraud_alerts a   -- no HIGH alert to explain it
                              WHERE a.transfer_id = t.transfer_id AND a.severity = 'HIGH')
           GROUP BY t.transfer_id, t.from_account_id, t.to_account_id, t.amount, t.fee
          HAVING COUNT(le.transfer_id) <> IF(t.fee > 0, 3, 2)
              OR SUM(le.amount) <> 0
              OR SUM(le.line_no = 1 AND le.account_id = t.from_account_id
                     AND le.amount = -(t.amount + t.fee)) <> 1
              OR SUM(le.line_no = 2 AND le.account_id = t.to_account_id
                     AND le.amount = t.amount) <> 1
              OR SUM(le.line_no = 3 AND la.account_type = 'FEES'
                     AND le.amount = t.fee) <> IF(t.fee > 0, 1, 0)) AS bad
  UNION ALL
  SELECT 'Accounts whose cached balance differs from the ledger',
         COUNT(*), IF(COUNT(*) = 0, 'PASS', 'FAIL')
    FROM accounts a
    LEFT JOIN (SELECT account_id, SUM(amount) AS total
                 FROM ledger_entries GROUP BY account_id) l
      ON l.account_id = a.account_id
   WHERE a.balance <> COALESCE(l.total, 0)
  UNION ALL
  SELECT 'Reversals that do not mirror their original payment',
         COUNT(*), IF(COUNT(*) = 0, 'PASS', 'FAIL')
    FROM transfers r
    JOIN transfers o ON o.transfer_id = r.reverses_transfer_id
   WHERE r.from_account_id <> o.to_account_id
      OR r.to_account_id <> o.from_account_id
      OR r.amount <> o.amount
      OR o.reverses_transfer_id IS NOT NULL
  UNION ALL
  SELECT 'Wallets whose held payments exceed their balance',
         COUNT(*), IF(COUNT(*) = 0, 'PASS', 'FAIL')
    FROM accounts a
    JOIN (SELECT from_account_id, SUM(amount + fee) AS held
            FROM v_transfer_details
           WHERE status = 'HELD'
           GROUP BY from_account_id) h ON h.from_account_id = a.account_id
   WHERE a.balance < h.held;
END //


-- =============================================================================
-- TRIGGERS (16)
-- =============================================================================

-- Balance upkeep (1): each ledger line moves its account's cached balance.
-- The CHECK on accounts.balance stops any wallet going below zero.
CREATE TRIGGER trg_ledger_entries_after_insert
AFTER INSERT ON ledger_entries FOR EACH ROW
BEGIN
  UPDATE accounts SET balance = balance + NEW.amount WHERE account_id = NEW.account_id;
END //

-- Fraud detection (1): every new transfer is checked in the same transaction.
CREATE TRIGGER trg_transfers_after_insert
AFTER INSERT ON transfers FOR EACH ROW
BEGIN
  CALL sp_evaluate_fraud_rules(NEW.transfer_id);
END //

-- Append-only guards (6): history is corrected with new rows, never edited.
CREATE TRIGGER trg_transfers_before_update
BEFORE UPDATE ON transfers FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'transfers is append-only: record a new transfer instead', MYSQL_ERRNO = 5010;
END //

CREATE TRIGGER trg_transfers_before_delete
BEFORE DELETE ON transfers FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'transfers is append-only: rows cannot be deleted', MYSQL_ERRNO = 5010;
END //

CREATE TRIGGER trg_ledger_entries_before_update
BEFORE UPDATE ON ledger_entries FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'ledger_entries is append-only: record a new transfer instead', MYSQL_ERRNO = 5010;
END //

CREATE TRIGGER trg_ledger_entries_before_delete
BEFORE DELETE ON ledger_entries FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'ledger_entries is append-only: rows cannot be deleted', MYSQL_ERRNO = 5010;
END //

CREATE TRIGGER trg_audit_log_before_update
BEFORE UPDATE ON audit_log FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_log is append-only', MYSQL_ERRNO = 5010;
END //

CREATE TRIGGER trg_audit_log_before_delete
BEFORE DELETE ON audit_log FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'audit_log is append-only', MYSQL_ERRNO = 5010;
END //

-- Approval guards (2): a request can be decided once; after that, and in its
-- requested content, it can never change or disappear.
CREATE TRIGGER trg_approval_requests_before_update
BEFORE UPDATE ON approval_requests FOR EACH ROW
BEGIN
  IF OLD.status <> 'PENDING'
     OR NOT (OLD.change_type <=> NEW.change_type AND OLD.target_id    <=> NEW.target_id
         AND OLD.field_name  <=> NEW.field_name  AND OLD.new_value    <=> NEW.new_value
         AND OLD.reason      <=> NEW.reason      AND OLD.requested_by <=> NEW.requested_by
         AND OLD.requested_at <=> NEW.requested_at) THEN
    SIGNAL SQLSTATE '45000'
      SET MESSAGE_TEXT = 'Approval requests cannot be edited once made or decided', MYSQL_ERRNO = 5012;
  END IF;
END //

CREATE TRIGGER trg_approval_requests_before_delete
BEFORE DELETE ON approval_requests FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000'
    SET MESSAGE_TEXT = 'Approval requests cannot be deleted', MYSQL_ERRNO = 5012;
END //

-- Audit (6): one audit_log row per changed column, with old and new values and
-- the actor from @app_user_id. Balance changes are not audited here because
-- the ledger already records every one of them.
CREATE TRIGGER trg_accounts_after_update
AFTER UPDATE ON accounts FOR EACH ROW
BEGIN
  IF NOT (OLD.status <=> NEW.status) THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('accounts', NEW.account_id, 'status', OLD.status, NEW.status, @app_user_id);
  END IF;
END //

CREATE TRIGGER trg_users_after_update
AFTER UPDATE ON users FOR EACH ROW
BEGIN
  INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
  SELECT 'users', NEW.user_id, c.column_name, c.old_value, c.new_value, @app_user_id
    FROM (SELECT 'role' AS column_name, OLD.role AS old_value, NEW.role AS new_value
          UNION ALL SELECT 'is_active', OLD.is_active, NEW.is_active
          UNION ALL SELECT 'email',     OLD.email,     NEW.email
          UNION ALL SELECT 'phone',     OLD.phone,     NEW.phone
          UNION ALL SELECT 'full_name', OLD.full_name, NEW.full_name
          UNION ALL SELECT 'password_hash',            -- log that it changed, never the hash
                           IF(OLD.password_hash <=> NEW.password_hash, NULL, '(hidden)'),
                           IF(OLD.password_hash <=> NEW.password_hash, NULL, '(changed)')
         ) AS c
   WHERE NOT (c.old_value <=> c.new_value);
END //

CREATE TRIGGER trg_fraud_rules_after_update
AFTER UPDATE ON fraud_rules FOR EACH ROW
BEGIN
  INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
  SELECT 'fraud_rules', NEW.rule_id, c.column_name, c.old_value, c.new_value, @app_user_id
    FROM (SELECT 'severity' AS column_name, OLD.severity AS old_value, NEW.severity AS new_value
          UNION ALL SELECT 'amount_threshold', OLD.amount_threshold, NEW.amount_threshold
          UNION ALL SELECT 'count_threshold',  OLD.count_threshold,  NEW.count_threshold
          UNION ALL SELECT 'window_minutes',   OLD.window_minutes,   NEW.window_minutes
          UNION ALL SELECT 'factor',           OLD.factor,           NEW.factor
          UNION ALL SELECT 'is_active',        OLD.is_active,        NEW.is_active
          UNION ALL SELECT 'rule_name',        OLD.rule_name,        NEW.rule_name
          UNION ALL SELECT 'description',      OLD.description,      NEW.description
         ) AS c
   WHERE NOT (c.old_value <=> c.new_value);
END //

CREATE TRIGGER trg_fraud_alerts_after_update
AFTER UPDATE ON fraud_alerts FOR EACH ROW
BEGIN
  INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
  SELECT 'fraud_alerts', NEW.alert_id, c.column_name, c.old_value, c.new_value, @app_user_id
    FROM (SELECT 'status' AS column_name, OLD.status AS old_value, NEW.status AS new_value
          UNION ALL SELECT 'reviewed_by', OLD.reviewed_by, NEW.reviewed_by
          UNION ALL SELECT 'review_note', OLD.review_note, NEW.review_note
         ) AS c
   WHERE NOT (c.old_value <=> c.new_value);
END //

CREATE TRIGGER trg_wallet_limits_after_update
AFTER UPDATE ON wallet_limits FOR EACH ROW
BEGIN
  INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
  SELECT 'wallet_limits', NEW.account_id, CONCAT(NEW.limit_type, '.', c.column_name),
         c.old_value, c.new_value, @app_user_id
    FROM (SELECT 'current_amount' AS column_name, OLD.current_amount AS old_value,
                 NEW.current_amount AS new_value
          UNION ALL SELECT 'pending_amount', OLD.pending_amount, NEW.pending_amount
          UNION ALL SELECT 'pending_from',   OLD.pending_from,   NEW.pending_from
         ) AS c
   WHERE NOT (c.old_value <=> c.new_value);
END //

CREATE TRIGGER trg_policies_after_update
AFTER UPDATE ON policies FOR EACH ROW
BEGIN
  IF NOT (OLD.policy_value <=> NEW.policy_value) THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('policies', NEW.policy_id, 'policy_value', OLD.policy_value, NEW.policy_value, @app_user_id);
  END IF;
END //

DELIMITER ;

-- -----------------------------------------------------------------------------
-- Reference data
-- -----------------------------------------------------------------------------
-- The five fraud rules with their default thresholds. The HIGH ones hold the
-- payment for an analyst.
INSERT INTO fraud_rules
  (rule_code, rule_name, description, severity, amount_threshold, count_threshold, window_minutes, factor)
VALUES
  ('VELOCITY',        'Velocity',
   'Many outgoing transfers from one wallet in a short window',
   'MEDIUM', NULL,     5,    10,    NULL),
  ('AMOUNT_SPIKE',    'Amount spike',
   'Amount far above the wallet''s recent average outgoing transfer',
   'MEDIUM', 2000.00,  3,    43200, 5.00),
  ('NEW_PAYEE_LARGE', 'New payee, large amount',
   'First ever payment to this recipient, above a set amount',
   'HIGH',   10000.00, NULL, NULL,  NULL),
  ('BALANCE_DRAIN',   'Balance drain',
   'One transfer takes most of the wallet''s balance',
   'HIGH',   5000.00,  NULL, NULL,  0.90),
  ('REPEATED_ALERTS', 'Repeated alerts',
   'A transfer that breaks a rule when other rules already flagged the wallet recently',
   'HIGH',   NULL,     2,    60,    NULL);

-- System-wide policies for limits, new-payee cooling and fees.
INSERT INTO policies (policy_code, policy_value, unit, description) VALUES
  ('DEFAULT_PER_TRANSFER_LIMIT', 25000.00, 'RUPEES',
   'Largest single payment or withdrawal for a wallet that has not set its own limit'),
  ('DEFAULT_DAILY_LIMIT',        50000.00, 'RUPEES',
   'Most a wallet can send in any 24 hours unless it sets its own limit'),
  ('LIMIT_RAISE_DELAY_HOURS',       24.00, 'HOURS',
   'How long a raised limit waits before it applies; lowering applies at once'),
  ('NEW_PAYEE_COOLING_HOURS',       24.00, 'HOURS',
   'How long a new recipient stays capped after the first payment to it or after it is saved'),
  ('NEW_PAYEE_COOLING_CAP',       5000.00, 'RUPEES',
   'Most that can be sent to a new recipient during the cooling period'),
  ('WITHDRAWAL_FEE_PERCENT',         0.10, 'PERCENT',
   'Withdrawal fee as a share of the amount'),
  ('WITHDRAWAL_FEE_MIN',             0.00, 'RUPEES',
   'Smallest withdrawal fee'),
  ('WITHDRAWAL_FEE_MAX',            25.00, 'RUPEES',
   'Largest withdrawal fee');

-- The two house accounts: SYSTEM stands in for the outside bank, FEES collects fees.
INSERT INTO accounts (account_id, account_no, user_id, account_type) VALUES
  (1, '1000000000', NULL, 'SYSTEM'),
  (2, '1000000001', NULL, 'FEES');
