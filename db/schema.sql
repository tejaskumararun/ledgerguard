-- LedgerGuard database schema
-- 11 tables, 1 view, 5 triggers, 3 stored procedures
-- Run: mysql -u root -p -e "source db/schema.sql"
-- Note: this drops and recreates the ledgerguard database.

DROP DATABASE IF EXISTS ledgerguard;
CREATE DATABASE ledgerguard CHARACTER SET utf8mb4;
USE ledgerguard;

-- users: customers, analysts and admins
CREATE TABLE users (
  user_id        INT UNSIGNED NOT NULL AUTO_INCREMENT,
  full_name      VARCHAR(100) NOT NULL,
  email          VARCHAR(255) NOT NULL,
  phone          VARCHAR(15)  NOT NULL,
  password_hash  VARCHAR(255) NOT NULL,
  role           ENUM('CUSTOMER','ANALYST','ADMIN') NOT NULL DEFAULT 'CUSTOMER',
  is_active      BOOLEAN      NOT NULL DEFAULT TRUE,
  created_at     DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (user_id),
  UNIQUE KEY uq_users_email (email),
  UNIQUE KEY uq_users_phone (phone),
  CONSTRAINT chk_users_phone CHECK (phone REGEXP '^[0-9]{10,15}$'),
  CONSTRAINT chk_users_email CHECK (email LIKE '%_@_%._%')
) ENGINE=InnoDB;

-- accounts: customer wallets plus two house accounts.
-- SYSTEM is the outside bank (deposits come from it, withdrawals go to it), FEES collects fees.
CREATE TABLE accounts (
  account_id    INT UNSIGNED NOT NULL AUTO_INCREMENT,
  account_no    CHAR(10)     NOT NULL,
  user_id       INT UNSIGNED NULL,                  -- NULL for the house accounts
  account_type  ENUM('WALLET','SYSTEM','FEES') NOT NULL DEFAULT 'WALLET',
  status        ENUM('ACTIVE','FROZEN') NOT NULL DEFAULT 'ACTIVE',
  balance       DECIMAL(14,2) NOT NULL DEFAULT 0.00,
  created_at    DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (account_id),
  UNIQUE KEY uq_accounts_account_no (account_no),
  UNIQUE KEY uq_accounts_user (user_id),
  CONSTRAINT fk_accounts_user FOREIGN KEY (user_id) REFERENCES users (user_id),
  CONSTRAINT chk_accounts_owner CHECK (
    (account_type = 'WALLET' AND user_id IS NOT NULL) OR
    (account_type <> 'WALLET' AND user_id IS NULL)),
  CONSTRAINT chk_accounts_balance CHECK (account_type = 'SYSTEM' OR balance >= 0),
  CONSTRAINT chk_accounts_no CHECK (account_no REGEXP '^[0-9]{10}$')
) ENGINE=InnoDB;

-- wallet_limits: a wallet's own spending limits (else the default from policies)
CREATE TABLE wallet_limits (
  account_id      INT UNSIGNED  NOT NULL,
  limit_type      ENUM('PER_TRANSFER','DAILY') NOT NULL,
  current_amount  DECIMAL(14,2) NOT NULL,
  pending_amount  DECIMAL(14,2) NULL,
  pending_from    DATETIME(6)   NULL,
  PRIMARY KEY (account_id, limit_type),
  CONSTRAINT fk_limits_account FOREIGN KEY (account_id) REFERENCES accounts (account_id),
  CONSTRAINT chk_limits_current CHECK (current_amount > 0),
  CONSTRAINT chk_limits_pending CHECK (
    (pending_amount IS NULL AND pending_from IS NULL) OR
    (pending_amount IS NOT NULL AND pending_from IS NOT NULL AND pending_amount > 0))
) ENGINE=InnoDB;

-- payees: wallets a user has saved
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

-- transfers: one row per money movement
CREATE TABLE transfers (
  transfer_id          BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  idempotency_key      VARCHAR(64)   NOT NULL,      -- stops the same form being paid twice
  from_account_id      INT UNSIGNED  NOT NULL,
  to_account_id        INT UNSIGNED  NOT NULL,
  amount               DECIMAL(14,2) NOT NULL,
  fee                  DECIMAL(14,2) NOT NULL DEFAULT 0.00,
  reverses_transfer_id BIGINT UNSIGNED NULL,
  note                 VARCHAR(140)  NULL,
  created_at           DATETIME(6)   NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (transfer_id),
  UNIQUE KEY uq_transfers_idempotency (idempotency_key),
  UNIQUE KEY uq_transfers_reverses (reverses_transfer_id),
  KEY idx_transfers_from_time (from_account_id, created_at),
  KEY idx_transfers_to_time   (to_account_id, created_at),
  KEY idx_transfers_pair      (from_account_id, to_account_id),
  CONSTRAINT fk_transfers_from     FOREIGN KEY (from_account_id)      REFERENCES accounts (account_id),
  CONSTRAINT fk_transfers_to       FOREIGN KEY (to_account_id)        REFERENCES accounts (account_id),
  CONSTRAINT fk_transfers_reverses FOREIGN KEY (reverses_transfer_id) REFERENCES transfers (transfer_id),
  CONSTRAINT chk_transfers_amount   CHECK (amount > 0),
  CONSTRAINT chk_transfers_fee      CHECK (fee >= 0 AND (reverses_transfer_id IS NULL OR fee = 0)),
  CONSTRAINT chk_transfers_accounts CHECK (from_account_id <> to_account_id)
) ENGINE=InnoDB;

-- ledger_entries: weak entity of transfers. Each transfer has a debit line (negative)
-- and a credit line (positive), so all the lines add up to zero.
CREATE TABLE ledger_entries (
  transfer_id  BIGINT UNSIGNED  NOT NULL,
  line_no      TINYINT UNSIGNED NOT NULL,
  account_id   INT UNSIGNED  NOT NULL,
  amount       DECIMAL(14,2) NOT NULL,
  PRIMARY KEY (transfer_id, line_no),
  UNIQUE KEY uq_ledger_account_transfer (account_id, transfer_id),
  CONSTRAINT fk_ledger_transfer FOREIGN KEY (transfer_id) REFERENCES transfers (transfer_id),
  CONSTRAINT fk_ledger_account  FOREIGN KEY (account_id)  REFERENCES accounts (account_id),
  CONSTRAINT chk_ledger_line   CHECK (line_no BETWEEN 1 AND 9),
  CONSTRAINT chk_ledger_amount CHECK (amount <> 0)
) ENGINE=InnoDB;

-- fraud_rules: the fraud rules and their thresholds
CREATE TABLE fraud_rules (
  rule_id           SMALLINT UNSIGNED NOT NULL AUTO_INCREMENT,
  rule_code         VARCHAR(30)  NOT NULL,
  rule_name         VARCHAR(80)  NOT NULL,
  description       VARCHAR(255) NOT NULL,
  severity          ENUM('LOW','MEDIUM','HIGH') NOT NULL,
  amount_threshold  DECIMAL(14,2) NULL,
  count_threshold   INT UNSIGNED  NULL,
  window_minutes    INT UNSIGNED  NULL,
  factor            DECIMAL(6,2)  NULL,
  is_active         BOOLEAN NOT NULL DEFAULT TRUE,
  PRIMARY KEY (rule_id),
  UNIQUE KEY uq_fraud_rules_code (rule_code),
  CONSTRAINT chk_rules_amount CHECK (amount_threshold IS NULL OR amount_threshold >= 0),
  CONSTRAINT chk_rules_count  CHECK (count_threshold  IS NULL OR count_threshold >= 1),
  CONSTRAINT chk_rules_window CHECK (window_minutes   IS NULL OR window_minutes  >= 1),
  CONSTRAINT chk_rules_factor CHECK (factor           IS NULL OR factor > 0),
  CONSTRAINT chk_rules_params CHECK (
    (rule_code = 'VELOCITY'        AND count_threshold IS NOT NULL AND window_minutes IS NOT NULL) OR
    (rule_code = 'AMOUNT_SPIKE'    AND amount_threshold IS NOT NULL AND count_threshold IS NOT NULL
                                   AND window_minutes IS NOT NULL AND factor IS NOT NULL) OR
    (rule_code = 'NEW_PAYEE_LARGE' AND amount_threshold IS NOT NULL) OR
    (rule_code = 'BALANCE_DRAIN'   AND amount_threshold IS NOT NULL AND factor IS NOT NULL AND factor <= 1) OR
    (rule_code = 'REPEATED_ALERTS' AND count_threshold IS NOT NULL AND window_minutes IS NOT NULL))
) ENGINE=InnoDB;

-- fraud_alerts: raised when a rule flags a transfer, then reviewed by an analyst
CREATE TABLE fraud_alerts (
  alert_id     BIGINT UNSIGNED  NOT NULL AUTO_INCREMENT,
  transfer_id  BIGINT UNSIGNED  NOT NULL,
  rule_id      SMALLINT UNSIGNED NOT NULL,
  severity     ENUM('LOW','MEDIUM','HIGH') NOT NULL,
  details      VARCHAR(255) NOT NULL,
  status       ENUM('OPEN','CONFIRMED_FRAUD','FALSE_ALARM') NOT NULL DEFAULT 'OPEN',
  reviewed_by  INT UNSIGNED NULL,
  reviewed_at  DATETIME(6)  NULL,
  review_note  VARCHAR(255) NULL,
  created_at   DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (alert_id),
  UNIQUE KEY uq_alerts_transfer_rule (transfer_id, rule_id),
  KEY idx_alerts_status_time (status, created_at),
  KEY idx_alerts_rule (rule_id),
  KEY idx_alerts_reviewer (reviewed_by),
  CONSTRAINT fk_alerts_transfer FOREIGN KEY (transfer_id) REFERENCES transfers (transfer_id),
  CONSTRAINT fk_alerts_rule     FOREIGN KEY (rule_id)     REFERENCES fraud_rules (rule_id),
  CONSTRAINT fk_alerts_reviewer FOREIGN KEY (reviewed_by) REFERENCES users (user_id),
  CONSTRAINT chk_alerts_review CHECK (
    (status = 'OPEN'  AND reviewed_by IS NULL     AND reviewed_at IS NULL) OR
    (status <> 'OPEN' AND reviewed_by IS NOT NULL AND reviewed_at IS NOT NULL))
) ENGINE=InnoDB;

-- policies: system-wide settings such as the default limits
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

-- approval_requests: maker-checker. One staff member asks, a different one decides.
CREATE TABLE approval_requests (
  approval_id    BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  change_type    ENUM('UNFREEZE_WALLET','REVERSE_TRANSFER','UPDATE_RULE','UPDATE_POLICY','CHANGE_ROLE') NOT NULL,
  target_id      BIGINT UNSIGNED NOT NULL,
  field_name     VARCHAR(30)  NULL,
  new_value      VARCHAR(255) NULL,
  reason         VARCHAR(255) NOT NULL,
  status         ENUM('PENDING','APPROVED','REJECTED') NOT NULL DEFAULT 'PENDING',
  requested_by   INT UNSIGNED NOT NULL,
  requested_at   DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  decided_by     INT UNSIGNED NULL,
  decided_at     DATETIME(6)  NULL,
  decision_note  VARCHAR(255) NULL,
  PRIMARY KEY (approval_id),
  KEY idx_approvals_status_time (status, requested_at),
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

-- audit_log: one row per changed column, written by the audit triggers
CREATE TABLE audit_log (
  audit_id       BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
  table_name     VARCHAR(30)  NOT NULL,
  record_id      BIGINT UNSIGNED NOT NULL,
  column_name    VARCHAR(30)  NOT NULL,
  old_value      VARCHAR(255) NULL,
  new_value      VARCHAR(255) NULL,
  actor_user_id  INT UNSIGNED NULL,                 -- from @app_user_id
  created_at     DATETIME(6)  NOT NULL DEFAULT CURRENT_TIMESTAMP(6),
  PRIMARY KEY (audit_id),
  KEY idx_audit_record (table_name, record_id),
  KEY idx_audit_actor (actor_user_id),
  CONSTRAINT fk_audit_actor FOREIGN KEY (actor_user_id) REFERENCES users (user_id),
  CONSTRAINT chk_audit_table CHECK (table_name IN
    ('accounts','users','fraud_rules','fraud_alerts','wallet_limits','policies'))
) ENGINE=InnoDB;

-- View: transfers with their type and the names on both sides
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
       t.idempotency_key
  FROM transfers t
  JOIN accounts fa ON fa.account_id = t.from_account_id
  JOIN accounts ta ON ta.account_id = t.to_account_id
  LEFT JOIN users fu ON fu.user_id = fa.user_id
  LEFT JOIN users tu ON tu.user_id = ta.user_id;


DELIMITER //

-- sp_transfer: the only way money moves (deposit, withdrawal or payment).
-- Errors: 5001 bad amount, 5002 same account, 5003 not found, 5004/5005 frozen,
-- 5006 insufficient funds, 5008 house account, 5030 per-transfer limit, 5031 daily limit.
CREATE PROCEDURE sp_transfer(
  IN  p_key          VARCHAR(64),
  IN  p_from         INT UNSIGNED,
  IN  p_to           INT UNSIGNED,
  IN  p_amount       DECIMAL(14,2),
  IN  p_note         VARCHAR(140),
  OUT p_transfer_id  BIGINT UNSIGNED,
  OUT p_result       VARCHAR(10)
)
BEGIN
  DECLARE v_from_type   VARCHAR(10);
  DECLARE v_from_status VARCHAR(10);
  DECLARE v_balance     DECIMAL(14,2);
  DECLARE v_to_type     VARCHAR(10);
  DECLARE v_to_status   VARCHAR(10);
  DECLARE v_limit       DECIMAL(14,2);
  DECLARE v_sent        DECIMAL(14,2);
  DECLARE v_msg         VARCHAR(200);
  DECLARE v_locked      INT;

  -- on any error, undo everything and pass the error on
  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  SET p_transfer_id = NULL, p_result = NULL;

  IF p_amount IS NULL OR p_amount <= 0 THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Amount must be greater than zero', MYSQL_ERRNO = 5001;
  END IF;
  IF p_from = p_to THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Choose two different accounts', MYSQL_ERRNO = 5002;
  END IF;

  START TRANSACTION;

  -- lock both accounts until the transfer finishes, always the lower account_id first.
  -- If A pays B while B pays A, both start with the same row, so one waits for the
  -- other and they cannot deadlock. FORCE INDEX makes MySQL read in account_id order.
  SELECT COUNT(*) INTO v_locked
    FROM accounts FORCE INDEX (PRIMARY)
   WHERE account_id IN (p_from, p_to)
     FOR UPDATE;

  -- read both accounts (their rows are already locked)
  SELECT account_type, status, balance INTO v_from_type, v_from_status, v_balance
    FROM accounts WHERE account_id = p_from FOR UPDATE;
  SELECT account_type, status INTO v_to_type, v_to_status
    FROM accounts WHERE account_id = p_to FOR UPDATE;

  IF v_from_type IS NULL OR v_to_type IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Account not found', MYSQL_ERRNO = 5003;
  END IF;
  IF v_from_type = 'FEES' OR v_to_type = 'FEES' OR (v_from_type <> 'WALLET' AND v_to_type <> 'WALLET') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'House accounts cannot be used directly', MYSQL_ERRNO = 5008;
  END IF;
  IF v_from_status = 'FROZEN' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The sending wallet is frozen', MYSQL_ERRNO = 5004;
  END IF;
  IF v_to_status = 'FROZEN' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The receiving wallet is frozen', MYSQL_ERRNO = 5005;
  END IF;

  -- limits and balance apply only to money leaving a customer wallet
  IF v_from_type = 'WALLET' THEN
    SELECT COALESCE(
             (SELECT current_amount FROM wallet_limits
               WHERE account_id = p_from AND limit_type = 'PER_TRANSFER'),
             (SELECT policy_value FROM policies WHERE policy_code = 'DEFAULT_PER_TRANSFER_LIMIT'))
      INTO v_limit;
    IF p_amount > v_limit THEN
      SET v_msg = CONCAT('Above your per-transfer limit of Rs ', FORMAT(v_limit, 2));
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5030;
    END IF;

    SELECT COALESCE(
             (SELECT current_amount FROM wallet_limits
               WHERE account_id = p_from AND limit_type = 'DAILY'),
             (SELECT policy_value FROM policies WHERE policy_code = 'DEFAULT_DAILY_LIMIT'))
      INTO v_limit;
    SELECT COALESCE(SUM(amount), 0) INTO v_sent
      FROM transfers
     WHERE from_account_id = p_from AND created_at > NOW(6) - INTERVAL 1 DAY;
    IF v_sent + p_amount > v_limit THEN
      SET v_msg = CONCAT('Over your daily limit of Rs ', FORMAT(v_limit, 2), ' (Rs ',
                         FORMAT(GREATEST(v_limit - v_sent, 0), 2), ' left today)');
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = v_msg, MYSQL_ERRNO = 5031;
    END IF;

    IF v_balance < p_amount THEN
      SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Insufficient funds', MYSQL_ERRNO = 5006;
    END IF;
  END IF;

  INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount, note)
  VALUES (p_key, p_from, p_to, p_amount, p_note);
  SET p_transfer_id = LAST_INSERT_ID();

  -- debit the sender, credit the receiver (the trigger updates the balances)
  INSERT INTO ledger_entries (transfer_id, line_no, account_id, amount)
  VALUES (p_transfer_id, 1, p_from, -p_amount),
         (p_transfer_id, 2, p_to,    p_amount);

  COMMIT;
  SET p_result = 'COMPLETED';
END //

-- sp_review_alert: an analyst marks an alert as fraud or a false alarm.
-- Confirmed fraud also freezes the sender's wallet.
CREATE PROCEDURE sp_review_alert(
  IN p_alert_id    BIGINT UNSIGNED,
  IN p_analyst_id  INT UNSIGNED,
  IN p_decision    VARCHAR(20),
  IN p_note        VARCHAR(255)
)
BEGIN
  DECLARE v_status  VARCHAR(20);
  DECLARE v_from    INT UNSIGNED;

  DECLARE EXIT HANDLER FOR SQLEXCEPTION
  BEGIN
    ROLLBACK;
    RESIGNAL;
  END;

  IF p_decision NOT IN ('CONFIRMED_FRAUD', 'FALSE_ALARM') THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Choose Confirm fraud or False alarm', MYSQL_ERRNO = 5023;
  END IF;

  START TRANSACTION;

  SELECT a.status, t.from_account_id INTO v_status, v_from
    FROM fraud_alerts a
    JOIN transfers t ON t.transfer_id = a.transfer_id
   WHERE a.alert_id = p_alert_id
     FOR UPDATE;

  IF v_status IS NULL THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Alert not found', MYSQL_ERRNO = 5020;
  END IF;
  IF v_status <> 'OPEN' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'This alert was already reviewed', MYSQL_ERRNO = 5021;
  END IF;

  UPDATE fraud_alerts
     SET status = p_decision, reviewed_by = p_analyst_id, reviewed_at = NOW(6), review_note = p_note
   WHERE alert_id = p_alert_id;

  IF p_decision = 'CONFIRMED_FRAUD' THEN
    UPDATE accounts SET status = 'FROZEN' WHERE account_id = v_from AND account_type = 'WALLET';
  END IF;

  COMMIT;
END //

-- sp_account_statement: an account's ledger lines between two dates with a running balance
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
         IF(le.amount < 0, 'DEBIT', 'CREDIT')                   AS entry_side,
         IF(le.amount < 0, d.to_account_no, d.from_account_no)  AS counterparty_account_no,
         IF(le.amount < 0, d.to_name, d.from_name)              AS counterparty_name,
         d.note,
         le.amount,
         v_opening + SUM(le.amount) OVER (ORDER BY le.transfer_id) AS running_balance
    FROM ledger_entries le
    JOIN v_transfer_details d ON d.transfer_id = le.transfer_id
   WHERE le.account_id = p_account_id
     AND d.created_at >= p_from_date
     AND d.created_at <  p_to_date + INTERVAL 1 DAY
   ORDER BY le.transfer_id;
END //


-- Trigger 1: each ledger line updates its account's balance
CREATE TRIGGER trg_ledger_entries_after_insert
AFTER INSERT ON ledger_entries FOR EACH ROW
BEGIN
  UPDATE accounts SET balance = balance + NEW.amount WHERE account_id = NEW.account_id;
END //

-- Trigger 2: fraud check on every new transfer out of a wallet
CREATE TRIGGER trg_transfers_after_insert
AFTER INSERT ON transfers FOR EACH ROW
BEGIN
  DECLARE v_from_type  VARCHAR(10);
  DECLARE v_to_type    VARCHAR(10);
  DECLARE v_rule_id    SMALLINT UNSIGNED;
  DECLARE v_severity   VARCHAR(10);
  DECLARE v_amount_thr DECIMAL(14,2);
  DECLARE v_count_thr  INT UNSIGNED;
  DECLARE v_window     INT UNSIGNED;
  DECLARE v_count      INT UNSIGNED;

  SELECT account_type INTO v_from_type FROM accounts WHERE account_id = NEW.from_account_id;
  SELECT account_type INTO v_to_type   FROM accounts WHERE account_id = NEW.to_account_id;

  IF v_from_type = 'WALLET' THEN

    -- VELOCITY: too many transfers from one wallet in a short time
    SET v_rule_id = NULL;
    SELECT rule_id, severity, count_threshold, window_minutes
      INTO v_rule_id, v_severity, v_count_thr, v_window
      FROM fraud_rules WHERE rule_code = 'VELOCITY' AND is_active;
    IF v_rule_id IS NOT NULL THEN
      SELECT COUNT(*) INTO v_count
        FROM transfers
       WHERE from_account_id = NEW.from_account_id
         AND created_at > NEW.created_at - INTERVAL v_window MINUTE;
      IF v_count = v_count_thr THEN
        INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
        VALUES (NEW.transfer_id, v_rule_id, v_severity,
                CONCAT(v_count, ' transfers within ', v_window, ' minutes'));
      END IF;
    END IF;

    -- NEW_PAYEE_LARGE: first ever payment to this wallet, and a large amount
    SET v_rule_id = NULL;
    SELECT rule_id, severity, amount_threshold
      INTO v_rule_id, v_severity, v_amount_thr
      FROM fraud_rules WHERE rule_code = 'NEW_PAYEE_LARGE' AND is_active;
    IF v_rule_id IS NOT NULL AND v_to_type = 'WALLET' AND NEW.amount >= v_amount_thr THEN
      SELECT COUNT(*) INTO v_count
        FROM transfers
       WHERE from_account_id = NEW.from_account_id
         AND to_account_id = NEW.to_account_id
         AND transfer_id < NEW.transfer_id;
      IF v_count = 0 THEN
        INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
        VALUES (NEW.transfer_id, v_rule_id, v_severity,
                CONCAT('First payment to this recipient: Rs ', FORMAT(NEW.amount, 2)));
      END IF;
    END IF;

  END IF;
END //

-- Trigger 3: log when a wallet is frozen or unfrozen
CREATE TRIGGER trg_accounts_after_update
AFTER UPDATE ON accounts FOR EACH ROW
BEGIN
  IF OLD.status <> NEW.status THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('accounts', NEW.account_id, 'status', OLD.status, NEW.status, @app_user_id);
  END IF;
END //

-- Trigger 4: log role changes and logins being turned on or off
CREATE TRIGGER trg_users_after_update
AFTER UPDATE ON users FOR EACH ROW
BEGIN
  IF OLD.role <> NEW.role THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('users', NEW.user_id, 'role', OLD.role, NEW.role, @app_user_id);
  END IF;
  IF OLD.is_active <> NEW.is_active THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('users', NEW.user_id, 'is_active', OLD.is_active, NEW.is_active, @app_user_id);
  END IF;
END //

-- Trigger 5: a recorded transfer can never be deleted
CREATE TRIGGER trg_transfers_before_delete
BEFORE DELETE ON transfers FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Transfers cannot be deleted', MYSQL_ERRNO = 5010;
END //

DELIMITER ;


-- Reference data
INSERT INTO fraud_rules
  (rule_code, rule_name, description, severity, amount_threshold, count_threshold, window_minutes)
VALUES
  ('VELOCITY', 'Velocity',
   'Many outgoing transfers from one wallet in a short time', 'MEDIUM', NULL, 5, 10),
  ('NEW_PAYEE_LARGE', 'New payee, large amount',
   'First payment to a recipient above a set amount', 'HIGH', 10000.00, NULL, NULL);

INSERT INTO policies (policy_code, policy_value, unit, description) VALUES
  ('DEFAULT_PER_TRANSFER_LIMIT', 25000.00, 'RUPEES', 'Largest single transfer if the wallet has no limit of its own'),
  ('DEFAULT_DAILY_LIMIT',        50000.00, 'RUPEES', 'Most a wallet can send in 24 hours if it has no limit of its own');

INSERT INTO accounts (account_id, account_no, user_id, account_type) VALUES
  (1, '1000000000', NULL, 'SYSTEM'),
  (2, '1000000001', NULL, 'FEES');
