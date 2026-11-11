-- LedgerGuard demo data. Run after schema.sql:
--   mysql -u root -p -e "source db/seed.sql"
-- Every demo login uses the password demo1234.
-- SET TIMESTAMP moves NOW() back in time for this session, so the history has real dates.
USE ledgerguard;

SET @real_now = NOW(6);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 21 DAY);

INSERT INTO users (user_id, full_name, email, phone, password_hash, role) VALUES
 (1, 'Meera Joshi',    'admin@example.com',    '9800000001', '$argon2id$v=19$m=65536,t=3,p=4$sKEwOKTp7raIpISwEGOXOQ$gKEQ5xAusfI2u+1xIgWoELEek5saiUbJLxu2OpjNvFU', 'ADMIN'),
 (2, 'Arjun Desai',    'admin2@example.com',   '9800000002', '$argon2id$v=19$m=65536,t=3,p=4$Uvso09jVAMPLbOOd+SS3vQ$35FT6a6yQSlfDvYFI2am8fdQ7dRsVOrr+IDX5aQTRFw', 'ADMIN'),
 (3, 'Vikram Rao',     'analyst@example.com',  '9800000003', '$argon2id$v=19$m=65536,t=3,p=4$ZwKwNPaRwwUgCYTmmELosA$vq04RCzdL+a3plx49Qc6UDwRkleQVzpvHNkWc83WpGs', 'ANALYST'),
 (4, 'Sneha Kulkarni', 'analyst2@example.com', '9800000004', '$argon2id$v=19$m=65536,t=3,p=4$Wrqcdz6E1gCKXHpEC+3zNw$p9P044dD+gsxm0beAmIJM8CUpUjamYwC4K5dBhPRkJM', 'ANALYST'),
 (5, 'Aarav Sharma',   'aarav@example.com',    '9800000005', '$argon2id$v=19$m=65536,t=3,p=4$X8Gq4YMQRqSbTaHeZsD10A$6TQ/6h8syZ0447N/b67I+G1lD3ohOY+eE9VI1VCVXKU', 'CUSTOMER'),
 (6, 'Priya Nair',     'priya@example.com',    '9800000006', '$argon2id$v=19$m=65536,t=3,p=4$e56cL6f6NRHCXXVhJjq0MA$sgouRwHGKXjNiSi1307S95i14m+MPUpbBE2XwJ2JuJE', 'CUSTOMER'),
 (7, 'Rohan Mehta',    'rohan@example.com',    '9800000007', '$argon2id$v=19$m=65536,t=3,p=4$qgtFxPLtYMASfYkJTlOrCA$7k03CVsPkRuY8WuSAFqRXbkDxXm9ZtGmv79SJ6hz4I4', 'CUSTOMER'),
 (8, 'Ananya Iyer',    'ananya@example.com',   '9800000008', '$argon2id$v=19$m=65536,t=3,p=4$7ZtD5qSLi1FW202/QaPl3w$559o8zMfXhsDI1oGnduB6Ma3FXRasmhCkNnLU1fxSDM', 'CUSTOMER'),
 (9, 'Kabir Singh',    'kabir@example.com',    '9800000009', '$argon2id$v=19$m=65536,t=3,p=4$ypCpB6JEnJrv+2dvsdQ4BA$rOXsPQrVzmV9iPFT0EP/H34zLtMvmZNNxpuW3dxPZT8', 'CUSTOMER');

-- accounts 1 (SYSTEM) and 2 (FEES) come from schema.sql
INSERT INTO accounts (account_id, account_no, user_id) VALUES
 (3, '4721093856', 5),   -- Aarav
 (4, '5830461279', 6),   -- Priya
 (5, '6194827305', 7),   -- Rohan
 (6, '7362059184', 8),   -- Ananya
 (7, '8047315962', 9);   -- Kabir

-- opening deposits
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 20 DAY);
CALL sp_transfer('seed-dep-aarav',  1, 3, 20000.00, 'Opening deposit', @t);
CALL sp_transfer('seed-dep-priya',  1, 4, 15000.00, 'Opening deposit', @t);
CALL sp_transfer('seed-dep-rohan',  1, 5,  8000.00, 'Opening deposit', @t);
CALL sp_transfer('seed-dep-ananya', 1, 6, 50000.00, 'Opening deposit', @t);
CALL sp_transfer('seed-dep-kabir',  1, 7,  1000.00, 'Opening deposit', @t);

SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 19 DAY);
INSERT INTO payees (user_id, payee_account_id, nickname) VALUES
 (5, 4, 'Priya N'), (5, 5, 'Rohan'),
 (6, 5, 'Rohan M'), (6, 3, 'Aarav'), (6, 6, 'Ananya'),
 (7, 3, 'Aarav S'),
 (8, 4, 'Priya');

-- normal payments over two weeks
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 15 DAY);
CALL sp_transfer('seed-p01', 3, 4,  500.00, 'Movie tickets',   @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 14 DAY);
CALL sp_transfer('seed-p02', 4, 5,  300.00, 'Chai and snacks', @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 12 DAY);
CALL sp_transfer('seed-p03', 5, 3,  200.00, NULL,              @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 11 DAY);
CALL sp_transfer('seed-p04', 6, 4, 1200.00, 'Book club',       @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 10 DAY);
CALL sp_transfer('seed-p05', 4, 3,  400.00, 'Lunch',           @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 8 DAY);
CALL sp_transfer('seed-p06', 4, 5,  350.00, NULL,              @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 7 DAY);
CALL sp_transfer('seed-w01', 4, 1, 1000.00, 'ATM cash',        @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 6 DAY);
CALL sp_transfer('seed-p07', 4, 6,  450.00, 'Concert split',   @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 5 DAY);
CALL sp_transfer('seed-p08', 3, 5,  800.00, 'Cab share',       @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 4 DAY);
CALL sp_transfer('seed-p09', 6, 5, 2500.00, 'Logo design',     @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 3 DAY);
CALL sp_transfer('seed-p10', 5, 4,  150.00, NULL,              @t);

SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 2 DAY);
INSERT INTO payees (user_id, payee_account_id, nickname) VALUES
 (6, 7, 'Kabir (laptop)'), (8, 7, 'Kabir consulting');

-- Rohan set a lower per-transfer limit, Ananya a higher daily limit
INSERT INTO wallet_limits (account_id, limit_type, current_amount) VALUES
 (5, 'PER_TRANSFER', 2000.00),
 (6, 'DAILY', 100000.00);

-- VELOCITY alert: Rohan makes 5 payments in 4 minutes
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 50 MINUTE);
CALL sp_transfer('seed-vel-1', 5, 3, 300.00, 'Dinner split', @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 49 MINUTE);
CALL sp_transfer('seed-vel-2', 5, 4, 200.00, NULL, @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 48 MINUTE);
CALL sp_transfer('seed-vel-3', 5, 6, 150.00, NULL, @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 47 MINUTE);
CALL sp_transfer('seed-vel-4', 5, 3, 300.00, 'Dinner split', @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 46 MINUTE);
CALL sp_transfer('seed-vel-5', 5, 4, 100.00, NULL, @t);

SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 30 MINUTE);
CALL sp_transfer('seed-p11', 4, 7, 9000.00, 'Laptop', @t);

-- NEW_PAYEE_LARGE alert: Ananya's first payment to Kabir is Rs 12,000
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 20 MINUTE);
CALL sp_transfer('seed-newpayee-1', 6, 7, 12000.00, 'Consulting fee', @t);

SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 10 MINUTE);
CALL sp_transfer('seed-w02', 3, 1, 18500.00, 'Withdrawal to bank', @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 5 MINUTE);
CALL sp_transfer('seed-w03', 7, 1, 6000.00, 'Withdrawal to bank', @t);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 4 MINUTE);
CALL sp_transfer('seed-p12', 5, 3, 2000.00, 'Bike repair', @t);

SET TIMESTAMP = DEFAULT;

-- quick check: 2 open alerts, and the ledger adds up to zero
SELECT r.rule_code, a.severity, a.details
  FROM fraud_alerts a JOIN fraud_rules r ON r.rule_id = a.rule_id
 ORDER BY a.alert_id;
SELECT SUM(amount) AS ledger_total FROM ledger_entries;
