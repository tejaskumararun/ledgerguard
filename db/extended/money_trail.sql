-- =============================================================================
-- LedgerGuard extended feature: money trail (recursive CTE)
--
-- Run as root AFTER schema.sql:   mysql -u root -p -e "source db/extended/money_trail.sql"
-- Then grant it to the app:       GRANT EXECUTE ON PROCEDURE ledgerguard.sp_money_trail
--                                   TO 'ledgerguard_app_role';
--
-- Follows money out of one wallet: its outgoing transfers since p_since, then
-- what each receiving wallet sent on after that money arrived, up to
-- p_max_hops hops. Withdrawals to the bank end a path, and reversals and
-- payments that never completed (still on hold, or rejected) are left out:
-- they moved no money. Each transfer appears once, at the smallest hop that reaches it. This
-- is how investigators spot "mule" wallets that receive stolen money and pass
-- it on.
-- =============================================================================
USE ledgerguard;

DROP PROCEDURE IF EXISTS sp_money_trail;

DELIMITER //
CREATE PROCEDURE sp_money_trail(
  IN p_account_id INT UNSIGNED,
  IN p_since      DATETIME(6),
  IN p_max_hops   TINYINT UNSIGNED
)
BEGIN
  WITH RECURSIVE trail AS (
    -- hop 1: money leaving the starting wallet
    SELECT 1 AS hop, t.transfer_id, t.to_account_id, t.created_at,
           CAST(CONCAT(',', t.from_account_id, ',', t.to_account_id, ',') AS CHAR(1000)) AS path
      FROM transfers t
      JOIN ledger_entries le ON le.transfer_id = t.transfer_id AND le.line_no = 1   -- completed
     WHERE t.from_account_id = p_account_id
       AND t.reverses_transfer_id IS NULL
       AND t.created_at >= p_since
    UNION ALL
    -- next hop: what the receiving wallet sent on after the money arrived
    SELECT tr.hop + 1, t.transfer_id, t.to_account_id, t.created_at,
           CONCAT(tr.path, t.to_account_id, ',')
      FROM trail tr
      JOIN accounts a  ON a.account_id = tr.to_account_id AND a.account_type = 'WALLET'
      JOIN transfers t ON t.from_account_id = tr.to_account_id
                      AND t.created_at >= tr.created_at
                      AND t.reverses_transfer_id IS NULL
      JOIN ledger_entries le ON le.transfer_id = t.transfer_id AND le.line_no = 1   -- completed
     WHERE tr.hop < p_max_hops
       AND LOCATE(CONCAT(',', t.to_account_id, ','), tr.path) = 0   -- no cycles
  )
  SELECT MIN(tr.hop) AS hop,
         d.transfer_id, d.created_at, d.transfer_type,
         d.from_account_no, d.from_name, d.to_account_no, d.to_name, d.amount
    FROM trail tr
    JOIN v_transfer_details d ON d.transfer_id = tr.transfer_id
   GROUP BY d.transfer_id, d.created_at, d.transfer_type,
            d.from_account_no, d.from_name, d.to_account_no, d.to_name, d.amount
   ORDER BY hop, d.created_at;
END //
DELIMITER ;
