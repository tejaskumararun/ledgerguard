-- LedgerGuard: database schema

CREATE DATABASE ledgerguard;
USE ledgerguard;

CREATE TABLE users (
  user_id        INT PRIMARY KEY AUTO_INCREMENT,
  full_name      VARCHAR(100) NOT NULL,
  email          VARCHAR(255) UNIQUE NOT NULL,
  phone          VARCHAR(15) UNIQUE NOT NULL,
  password_hash  VARCHAR(255) NOT NULL,
  role           ENUM('CUSTOMER','ANALYST','ADMIN') DEFAULT 'CUSTOMER',
  is_active      BOOLEAN DEFAULT TRUE,
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE accounts (
  account_id    INT PRIMARY KEY AUTO_INCREMENT,
  account_no    CHAR(10) UNIQUE NOT NULL,
  user_id       INT UNIQUE,
  account_type  ENUM('WALLET','SYSTEM','FEES') DEFAULT 'WALLET',
  status        ENUM('ACTIVE','FROZEN') DEFAULT 'ACTIVE',
  balance       DECIMAL(14,2) DEFAULT 0.00 CHECK (balance >= 0),
  created_at    DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (user_id) REFERENCES users(user_id)
);

CREATE TABLE wallet_limits (
  account_id      INT,
  limit_type      ENUM('PER_TRANSFER','DAILY'),
  current_amount  DECIMAL(14,2) NOT NULL,
  PRIMARY KEY (account_id, limit_type),
  FOREIGN KEY (account_id) REFERENCES accounts(account_id)
);

CREATE TABLE payees (
  user_id           INT,
  payee_account_id  INT,
  nickname          VARCHAR(50) NOT NULL,
  added_at          DATETIME DEFAULT CURRENT_TIMESTAMP,
  PRIMARY KEY (user_id, payee_account_id),
  FOREIGN KEY (user_id) REFERENCES users(user_id),
  FOREIGN KEY (payee_account_id) REFERENCES accounts(account_id)
);

CREATE TABLE transfers (
  transfer_id      BIGINT PRIMARY KEY AUTO_INCREMENT,
  idempotency_key  VARCHAR(64) UNIQUE NOT NULL,
  from_account_id  INT NOT NULL,
  to_account_id    INT NOT NULL,
  amount           DECIMAL(14,2) NOT NULL CHECK (amount > 0),
  fee              DECIMAL(14,2) DEFAULT 0.00,
  note             VARCHAR(140),
  created_at       DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (from_account_id) REFERENCES accounts(account_id),
  FOREIGN KEY (to_account_id) REFERENCES accounts(account_id)
);

CREATE TABLE ledger_entries (
  transfer_id  BIGINT,
  line_no      TINYINT,
  account_id   INT NOT NULL,
  amount       DECIMAL(14,2) NOT NULL,
  PRIMARY KEY (transfer_id, line_no),
  FOREIGN KEY (transfer_id) REFERENCES transfers(transfer_id),
  FOREIGN KEY (account_id) REFERENCES accounts(account_id)
);

CREATE TABLE fraud_rules (
  rule_id           SMALLINT PRIMARY KEY AUTO_INCREMENT,
  rule_code         VARCHAR(30) UNIQUE NOT NULL,
  rule_name         VARCHAR(80) NOT NULL,
  description       VARCHAR(255),
  severity          ENUM('LOW','MEDIUM','HIGH') NOT NULL,
  amount_threshold  DECIMAL(14,2),
  count_threshold   INT,
  window_minutes    INT,
  is_active         BOOLEAN DEFAULT TRUE
);

CREATE TABLE fraud_alerts (
  alert_id     BIGINT PRIMARY KEY AUTO_INCREMENT,
  transfer_id  BIGINT NOT NULL,
  rule_id      SMALLINT NOT NULL,
  severity     ENUM('LOW','MEDIUM','HIGH') NOT NULL,
  details      VARCHAR(255),
  status       ENUM('OPEN','CONFIRMED_FRAUD','FALSE_ALARM') DEFAULT 'OPEN',
  reviewed_by  INT,
  reviewed_at  DATETIME,
  review_note  VARCHAR(255),
  created_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (transfer_id) REFERENCES transfers(transfer_id),
  FOREIGN KEY (rule_id) REFERENCES fraud_rules(rule_id),
  FOREIGN KEY (reviewed_by) REFERENCES users(user_id)
);

CREATE TABLE policies (
  policy_id     SMALLINT PRIMARY KEY AUTO_INCREMENT,
  policy_code   VARCHAR(40) UNIQUE NOT NULL,
  policy_value  DECIMAL(14,2) NOT NULL,
  unit          ENUM('RUPEES','PERCENT','HOURS') NOT NULL,
  description   VARCHAR(255)
);

CREATE TABLE approval_requests (
  approval_id    BIGINT PRIMARY KEY AUTO_INCREMENT,
  change_type    ENUM('UNFREEZE_WALLET','CHANGE_ROLE') NOT NULL,
  target_id      BIGINT NOT NULL,
  new_value      VARCHAR(255),
  reason         VARCHAR(255) NOT NULL,
  status         ENUM('PENDING','APPROVED','REJECTED') DEFAULT 'PENDING',
  requested_by   INT NOT NULL,
  requested_at   DATETIME DEFAULT CURRENT_TIMESTAMP,
  decided_by     INT,
  decided_at     DATETIME,
  CHECK (decided_by <> requested_by),
  FOREIGN KEY (requested_by) REFERENCES users(user_id),
  FOREIGN KEY (decided_by) REFERENCES users(user_id)
);

CREATE TABLE audit_log (
  audit_id       BIGINT PRIMARY KEY AUTO_INCREMENT,
  table_name     VARCHAR(30) NOT NULL,
  record_id      BIGINT NOT NULL,
  column_name    VARCHAR(30) NOT NULL,
  old_value      VARCHAR(255),
  new_value      VARCHAR(255),
  actor_user_id  INT,
  created_at     DATETIME DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY (actor_user_id) REFERENCES users(user_id)
);

CREATE VIEW v_transfer_details AS
SELECT t.transfer_id, t.created_at, t.amount, t.note,
       fa.account_no AS from_account_no, fu.full_name AS from_name,
       ta.account_no AS to_account_no,   tu.full_name AS to_name
  FROM transfers t
  JOIN accounts fa ON fa.account_id = t.from_account_id
  JOIN accounts ta ON ta.account_id = t.to_account_id
  LEFT JOIN users fu ON fu.user_id = fa.user_id
  LEFT JOIN users tu ON tu.user_id = ta.user_id;


DELIMITER //

-- move money between two accounts in one transaction
CREATE PROCEDURE sp_transfer(IN p_key VARCHAR(64), IN p_from INT, IN p_to INT,
                             IN p_amount DECIMAL(14,2), IN p_note VARCHAR(140),
                             OUT p_transfer_id BIGINT, OUT p_result VARCHAR(10))
BEGIN
  DECLARE v_balance DECIMAL(14,2);
  DECLARE v_status VARCHAR(10);
  DECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN ROLLBACK; RESIGNAL; END;

  START TRANSACTION;
  SELECT balance, status INTO v_balance, v_status
    FROM accounts WHERE account_id = p_from FOR UPDATE;

  IF v_status = 'FROZEN' THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'The sending wallet is frozen';
  END IF;
  IF v_balance < p_amount THEN
    SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Insufficient funds';
  END IF;

  INSERT INTO transfers (idempotency_key, from_account_id, to_account_id, amount, note)
  VALUES (p_key, p_from, p_to, p_amount, p_note);
  SET p_transfer_id = LAST_INSERT_ID();

  INSERT INTO ledger_entries VALUES (p_transfer_id, 1, p_from, -p_amount),
                                    (p_transfer_id, 2, p_to,    p_amount);
  COMMIT;
  SET p_result = 'COMPLETED';
END //

-- an analyst decides an alert; confirmed fraud freezes the sender's wallet
CREATE PROCEDURE sp_review_alert(IN p_alert_id BIGINT, IN p_analyst_id INT,
                                 IN p_decision VARCHAR(20), IN p_note VARCHAR(255))
BEGIN
  UPDATE fraud_alerts
     SET status = p_decision, reviewed_by = p_analyst_id, reviewed_at = NOW(), review_note = p_note
   WHERE alert_id = p_alert_id AND status = 'OPEN';

  IF p_decision = 'CONFIRMED_FRAUD' THEN
    UPDATE accounts SET status = 'FROZEN'
     WHERE account_id = (SELECT t.from_account_id FROM fraud_alerts a
                           JOIN transfers t ON t.transfer_id = a.transfer_id
                          WHERE a.alert_id = p_alert_id);
  END IF;
END //

-- statement with a running balance
CREATE PROCEDURE sp_account_statement(IN p_account_id INT, IN p_from DATE, IN p_to DATE)
BEGIN
  SELECT t.transfer_id, t.created_at, t.note, le.amount,
         SUM(le.amount) OVER (ORDER BY le.transfer_id) AS running_balance
    FROM ledger_entries le
    JOIN transfers t ON t.transfer_id = le.transfer_id
   WHERE le.account_id = p_account_id
     AND DATE(t.created_at) BETWEEN p_from AND p_to;
END //

-- every ledger line updates its account's balance
CREATE TRIGGER trg_ledger_entries_after_insert
AFTER INSERT ON ledger_entries FOR EACH ROW
BEGIN
  UPDATE accounts SET balance = balance + NEW.amount WHERE account_id = NEW.account_id;
END //

-- fraud check: a large first payment to a new recipient raises an alert
CREATE TRIGGER trg_transfers_after_insert
AFTER INSERT ON transfers FOR EACH ROW
BEGIN
  IF NEW.amount >= 10000 AND NOT EXISTS (
       SELECT 1 FROM transfers
        WHERE from_account_id = NEW.from_account_id AND to_account_id = NEW.to_account_id
          AND transfer_id < NEW.transfer_id) THEN
    INSERT INTO fraud_alerts (transfer_id, rule_id, severity, details)
    SELECT NEW.transfer_id, rule_id, severity, 'First payment to this recipient'
      FROM fraud_rules WHERE rule_code = 'NEW_PAYEE_LARGE' AND is_active;
  END IF;
END //

-- log when a wallet is frozen or unfrozen
CREATE TRIGGER trg_accounts_after_update
AFTER UPDATE ON accounts FOR EACH ROW
BEGIN
  IF OLD.status <> NEW.status THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('accounts', NEW.account_id, 'status', OLD.status, NEW.status, @app_user_id);
  END IF;
END //

-- log role changes
CREATE TRIGGER trg_users_after_update
AFTER UPDATE ON users FOR EACH ROW
BEGIN
  IF OLD.role <> NEW.role THEN
    INSERT INTO audit_log (table_name, record_id, column_name, old_value, new_value, actor_user_id)
    VALUES ('users', NEW.user_id, 'role', OLD.role, NEW.role, @app_user_id);
  END IF;
END //

-- a recorded transfer can never be deleted
CREATE TRIGGER trg_transfers_before_delete
BEFORE DELETE ON transfers FOR EACH ROW
BEGIN
  SIGNAL SQLSTATE '45000' SET MESSAGE_TEXT = 'Transfers cannot be deleted';
END //

DELIMITER ;
