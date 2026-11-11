-- =============================================================================
-- LedgerGuard: demo data
--
-- Run as root AFTER schema.sql:   mysql -u root -p -e "source db/seed.sql"
-- Every demo login uses the password  demo1234  (Argon2id hashes below).
--
-- Story: 20 days of ordinary wallet activity, then in the last hour five
-- suspicious patterns, one per fraud rule. The alert queue starts with:
--   VELOCITY         Rohan made 5 payments in 4 minutes, paying Aarav Rs 300
--                    twice for the same dinner
--   AMOUNT_SPIKE     Priya paid Kabir Rs 9,000; she usually sends about Rs 500
--   NEW_PAYEE_LARGE  Ananya paid Kabir Rs 12,000, her first payment to him: ON HOLD
--   BALANCE_DRAIN    Aarav tried to withdraw Rs 18,500 of his Rs 19,900 (plus a
--                    Rs 18.50 fee): ON HOLD
--   REPEATED_ALERTS  Rohan, already flagged for velocity, paid Aarav Rs 2,000,
--                    ten times his usual (AMOUNT_SPIKE too): ON HOLD
-- HIGH alerts hold the payment: no money moves until an analyst decides, and
-- the sender sees it reserved. Kabir then cashed out Rs 6,000 of the Rs 10,000
-- he really has (Ananya's Rs 12,000 is still on hold) without tripping any
-- rule; the money-trail query (extended feature) shows Priya's money reaching
-- him.
--
-- Also ready for the demo:
--   * Rohan lowered his own per-transfer limit to Rs 2,000 ten days ago.
--   * Ananya asked two hours ago to raise her daily limit to Rs 1,00,000; the
--     raise is still pending for about 22 hours.
--   * Two requests wait for a second person's approval: reversing Rohan's
--     duplicate Rs 300 payment to Aarav, and tightening the velocity rule.
--
-- Staff: admin@ (Meera) and admin2@ (Arjun) are admins; analyst@ (Vikram) and
-- analyst2@ (Sneha) are analysts. Two of each, so there is always a second
-- person to approve.
--
-- Money only moves through sp_transfer, so the ledger is consistent. Past
-- dates use SET TIMESTAMP, which changes NOW() for this session only.
-- =============================================================================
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

-- accounts 1 (SYSTEM) and 2 (FEES) are created by schema.sql
INSERT INTO accounts (account_id, account_no, user_id) VALUES
 (3, '4721093856', 5),   -- Aarav
 (4, '5830461279', 6),   -- Priya
 (5, '6194827305', 7),   -- Rohan
 (6, '7362059184', 8),   -- Ananya
 (7, '8047315962', 9);   -- Kabir

-- Opening deposits
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 20 DAY);
CALL sp_transfer('seed-dep-aarav',  1, 3, 20000.00, 'Opening deposit', @t, @r);
CALL sp_transfer('seed-dep-priya',  1, 4, 15000.00, 'Opening deposit', @t, @r);
CALL sp_transfer('seed-dep-rohan',  1, 5,  8000.00, 'Opening deposit', @t, @r);
CALL sp_transfer('seed-dep-ananya', 1, 6, 50000.00, 'Opening deposit', @t, @r);
CALL sp_transfer('seed-dep-kabir',  1, 7,  1000.00, 'Opening deposit', @t, @r);

-- Saved payees (saving a payee a day or more in advance lifts the new-payee cap)
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 19 DAY);
INSERT INTO payees (user_id, payee_account_id, nickname) VALUES
 (5, 4, 'Priya N'), (5, 5, 'Rohan'),
 (6, 5, 'Rohan M'), (6, 3, 'Aarav'), (6, 6, 'Ananya'),
 (7, 3, 'Aarav S'),
 (8, 4, 'Priya');

-- Ordinary activity over the following two weeks
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 15 DAY);
CALL sp_transfer('seed-p01', 3, 4,  500.00, 'Movie tickets',   @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 14 DAY);
CALL sp_transfer('seed-p02', 4, 5,  300.00, 'Chai and snacks', @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 12 DAY);
CALL sp_transfer('seed-p03', 5, 3,  200.00, NULL,              @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 11 DAY);
CALL sp_transfer('seed-p04', 6, 4, 1200.00, 'Book club',       @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 10 DAY);
CALL sp_transfer('seed-p05', 4, 3,  400.00, 'Lunch',           @t, @r);
CALL sp_set_limit(5, 7, 'PER_TRANSFER', 2000.00, @effective_from);   -- Rohan lowers his limit: applies at once
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 8 DAY);
CALL sp_transfer('seed-p06', 4, 5,  350.00, NULL,              @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 7 DAY);
CALL sp_transfer('seed-w01', 4, 1, 1000.00, 'ATM cash',        @t, @r);   -- withdrawal: Rs 1 fee
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 6 DAY);
CALL sp_transfer('seed-p07', 4, 6,  450.00, 'Concert split',   @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 5 DAY);
CALL sp_transfer('seed-p08', 3, 5,  800.00, 'Cab share',       @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 4 DAY);
CALL sp_transfer('seed-p09', 6, 5, 2500.00, 'Logo design',     @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 3 DAY);
CALL sp_transfer('seed-p10', 5, 4,  150.00, NULL,              @t, @r);

-- Two days ago Priya and Ananya both saved Kabir as a payee
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 2 DAY);
INSERT INTO payees (user_id, payee_account_id, nickname) VALUES
 (6, 7, 'Kabir (laptop)'), (8, 7, 'Kabir consulting');

-- Two hours ago Ananya asked to raise her daily limit: it waits 24 hours
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 2 HOUR);
CALL sp_set_limit(6, 8, 'DAILY', 100000.00, @effective_from);

-- The last hour: one pattern per fraud rule
-- VELOCITY: Rohan sends 5 payments in 4 minutes. The 1st and 4th are the same
-- dinner paid twice: two separate requests, so idempotency rightly lets both
-- through, and the fix is a reversal (see the requests at the end).
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 50 MINUTE);
CALL sp_transfer('seed-vel-1', 5, 3, 300.00, 'Dinner split', @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 49 MINUTE);
CALL sp_transfer('seed-vel-2', 5, 4, 200.00, NULL, @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 48 MINUTE);
CALL sp_transfer('seed-vel-3', 5, 6, 150.00, NULL, @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 47 MINUTE);
CALL sp_transfer('seed-vel-4', 5, 3, 300.00, 'Dinner split', @t, @r);
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 46 MINUTE);
CALL sp_transfer('seed-vel-5', 5, 4, 100.00, NULL, @t, @r);

-- AMOUNT_SPIKE: Priya pays Kabir Rs 9,000
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 30 MINUTE);
CALL sp_transfer('seed-spike-1', 4, 7, 9000.00, 'Laptop', @t, @r);

-- NEW_PAYEE_LARGE: Ananya pays Kabir Rs 12,000
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 20 MINUTE);
CALL sp_transfer('seed-newpayee-1', 6, 7, 12000.00, 'Consulting fee', @t, @r);

-- BALANCE_DRAIN: Aarav withdraws Rs 18,500 to the bank (Rs 18.50 fee)
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 10 MINUTE);
CALL sp_transfer('seed-drain-1', 3, 1, 18500.00, 'Withdrawal to bank', @t, @r);

-- Kabir cashes out Rs 6,000 of his Rs 10,000: no rule fires
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 5 MINUTE);
CALL sp_transfer('seed-cashout-1', 7, 1, 6000.00, 'Withdrawal to bank', @t, @r);

-- REPEATED_ALERTS: Rohan pays Aarav Rs 2,000, ten times his usual Rs 200
-- (AMOUNT_SPIKE). With his VELOCITY alert 42 minutes ago, that is two different
-- rules within the hour: held. Last, so alerts 1 to 4 keep the order above.
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 4 MINUTE);
CALL sp_transfer('seed-repeat-1', 5, 3, 2000.00, 'Bike repair', @t, @r);

-- Two requests from Vikram waiting for a second person
SET TIMESTAMP = UNIX_TIMESTAMP(@real_now - INTERVAL 3 MINUTE);
SELECT transfer_id INTO @duplicate FROM transfers WHERE idempotency_key = 'seed-vel-4';
CALL sp_request_change(3, 'REVERSE_TRANSFER', @duplicate, NULL, NULL,
                       'Rohan reported paying Aarav Rs 300 twice by mistake', @a);
SELECT rule_id INTO @velocity FROM fraud_rules WHERE rule_code = 'VELOCITY';
CALL sp_request_change(3, 'UPDATE_RULE', @velocity, 'count_threshold', '4',
                       'Tighten velocity checks after this week''s incidents', @a);

SET TIMESTAMP = DEFAULT;
SET @app_user_id = NULL;

-- Expected: 6 open alerts (one per rule, plus Rohan's spike), 3 payments on
-- hold, 2 pending requests, every check PASS
SELECT r.rule_code, a.severity, a.details
  FROM fraud_alerts a JOIN fraud_rules r ON r.rule_id = a.rule_id
 ORDER BY a.alert_id;
SELECT transfer_id, from_name, to_name, amount, fee, status
  FROM v_transfer_details WHERE status = 'HELD' ORDER BY transfer_id;
SELECT approval_id, change_type, target_id, field_name, new_value, status
  FROM approval_requests ORDER BY approval_id;
CALL sp_verify_ledger();
