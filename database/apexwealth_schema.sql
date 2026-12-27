-- =============================================================================
-- ApexWealth — Portfolio Tracking & Rebalancing-Alert System
-- MySQL 8.0 DDL
--
-- Design notes (mirrors the ER diagram):
--   * Holdings rows are only ever written by the Orders process at the
--     application layer — there is no DB-level cascade from Orders into
--     Holdings, since that logic (recompute quantity, upsert the row) belongs
--     in application/service code, not a trigger. The schema simply makes it
--     impossible to write an orphaned Holdings/Orders row.
--   * ON DELETE behavior follows one rule throughout:
--       - FK -> Users (user-owned data)      => ON DELETE CASCADE
--         (deleting a user's account removes everything that belongs only
--          to them: their holdings, orders, targets, alert history)
--       - FK -> Sectors / Stocks (reference)  => ON DELETE RESTRICT
--         (admin-managed market data must not silently disappear while
--          live positions, orders, or history still reference it)
--   * All FK columns are NOT NULL — every relationship in the ER diagram is
--     "mandatory one" on the parent side, so partial/orphaned rows are
--     rejected at the database level, not just in application code.
-- =============================================================================

CREATE DATABASE IF NOT EXISTS apexwealth;
USE apexwealth;

SET FOREIGN_KEY_CHECKS = 0;

-- -----------------------------------------------------------------------------
-- Clean slate (safe to re-run in dev; comment this block out in production)
-- -----------------------------------------------------------------------------
DROP TABLE IF EXISTS Price_History;
DROP TABLE IF EXISTS Alert_Log;
DROP TABLE IF EXISTS Target_Allocations;
DROP TABLE IF EXISTS Orders;
DROP TABLE IF EXISTS Holdings;
DROP TABLE IF EXISTS Stocks;
DROP TABLE IF EXISTS Sectors;
DROP TABLE IF EXISTS Users;
SET FOREIGN_KEY_CHECKS = 1;

-- =============================================================================
-- 1. IDENTITY TABLE
-- =============================================================================

CREATE TABLE Users (
    user_id         INT AUTO_INCREMENT PRIMARY KEY,
    username        VARCHAR(50)     ,
    password_hash   VARCHAR(255)    NOT NULL,
    full_name       VARCHAR(150),
    cash_balance    DECIMAL(15,2)   NOT NULL DEFAULT 100000.00
                        CONSTRAINT chk_users_cash_balance_nonneg CHECK (cash_balance >= 0),
    created_at      TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT uq_users_username UNIQUE (username)
);

ALTER TABLE Users COMMENT = 'Investor accounts. Each user independently owns their Holdings, Orders, and Target_Allocations.';
-- Users.cash_balance: Simulated brokerage cash balance; starts at 100,000.

-- =============================================================================
-- 2. REFERENCE TABLES (admin-managed market data)
-- =============================================================================

CREATE TABLE Sectors (
    sector_id       INT AUTO_INCREMENT PRIMARY KEY,
    sector_name     VARCHAR(50)     NOT NULL,

    CONSTRAINT uq_sectors_sector_name UNIQUE (sector_name)
);

ALTER TABLE Sectors COMMENT = 'Seeded once by admin. Exactly 3 rows expected: Tech, Banking, Energy.';

CREATE TABLE Stocks (
    stock_id        INT AUTO_INCREMENT PRIMARY KEY,
    ticker          VARCHAR(10)     NOT NULL,
    company_name    VARCHAR(150)    NOT NULL,
    sector_id       INTEGER         NOT NULL,
    current_price   DECIMAL(15,2)   NOT NULL
                        CONSTRAINT chk_stocks_price_positive CHECK (current_price > 0),

    CONSTRAINT uq_stocks_ticker UNIQUE (ticker),

    CONSTRAINT fk_stocks_sector
        FOREIGN KEY (sector_id) REFERENCES Sectors (sector_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE
);

ALTER TABLE Stocks COMMENT = 'Admin-managed instrument catalog. current_price is the only column admin ever updates post-seed (simulates market movement).';
-- Stocks.current_price: Updated only by the admin market-simulation process; never written by investor actions.

CREATE INDEX idx_stocks_sector_id ON Stocks (sector_id);

-- =============================================================================
-- 3. TRANSACTIONAL & PREFERENCE TABLES (investor-owned)
-- =============================================================================

-- Holdings: written/modified exclusively by the Orders process — never
-- directly. The UNIQUE(user_id, stock_id) constraint is what makes an
-- "upsert quantity on execution" pattern possible/safe at the DB level.
CREATE TABLE Holdings (
    holding_id      INT AUTO_INCREMENT PRIMARY KEY,
    user_id         INTEGER         NOT NULL,
    stock_id        INTEGER         NOT NULL,
    quantity        INTEGER         NOT NULL DEFAULT 0
                        CONSTRAINT chk_holdings_quantity_nonneg CHECK (quantity >= 0),

    CONSTRAINT uq_holdings_user_stock UNIQUE (user_id, stock_id),

    CONSTRAINT fk_holdings_user
        FOREIGN KEY (user_id) REFERENCES Users (user_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,

    CONSTRAINT fk_holdings_stock
        FOREIGN KEY (stock_id) REFERENCES Stocks (stock_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE
);

ALTER TABLE Holdings COMMENT = 'One row per (user, stock) the user has ever traded. Populated/modified only via the Orders process, never directly.';

CREATE INDEX idx_holdings_user_id  ON Holdings (user_id);
CREATE INDEX idx_holdings_stock_id ON Holdings (stock_id);

-- Orders: the only write path into Holdings (enforced at application layer).
CREATE TABLE Orders (
    order_id        INT AUTO_INCREMENT PRIMARY KEY,
    user_id         INTEGER         NOT NULL,
    stock_id        INTEGER         NOT NULL,
    order_type      VARCHAR(4)      NOT NULL
                        CONSTRAINT chk_orders_type CHECK (order_type IN ('BUY', 'SELL')),
    quantity        INTEGER         NOT NULL
                        CONSTRAINT chk_orders_quantity_positive CHECK (quantity > 0),
    price_at_trade  DECIMAL(15,2)   NOT NULL
                        CONSTRAINT chk_orders_price_positive CHECK (price_at_trade > 0),
    status          VARCHAR(10)     NOT NULL
                        CONSTRAINT chk_orders_status CHECK (status IN ('EXECUTED', 'REJECTED')),
    created_at      TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_orders_user
        FOREIGN KEY (user_id) REFERENCES Users (user_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,

    CONSTRAINT fk_orders_stock
        FOREIGN KEY (stock_id) REFERENCES Stocks (stock_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE
);

ALTER TABLE Orders COMMENT = 'Investor-placed buy/sell orders. price_at_trade is a snapshot of Stocks.current_price at execution time.';
-- Orders.price_at_trade: Snapshot value — intentionally decoupled from Stocks.current_price, which changes after the fact.

CREATE INDEX idx_orders_user_id  ON Orders (user_id);
CREATE INDEX idx_orders_stock_id ON Orders (stock_id);

-- Target_Allocations: one row per (user, sector) they've set a target for.
CREATE TABLE Target_Allocations (
    target_id           INT AUTO_INCREMENT PRIMARY KEY,
    user_id              INTEGER        NOT NULL,
    sector_id            INTEGER        NOT NULL,
    target_percent       DECIMAL(5,2)   NOT NULL
                             CONSTRAINT chk_target_percent_range CHECK (target_percent >= 0 AND target_percent <= 100),
    tolerance_percent    DECIMAL(5,2)   NOT NULL DEFAULT 5.00
                             CONSTRAINT chk_tolerance_percent_nonneg CHECK (tolerance_percent >= 0),
    last_rebalanced_at   TIMESTAMP      NULL,
    -- 1 while this sector is out of tolerance AND an alert has already been
    -- logged for that breach; cleared when it returns within tolerance or the
    -- user edits the target. Ensures one alert per breach, not one per check.
    alert_open           BOOLEAN        NOT NULL DEFAULT FALSE,

    CONSTRAINT uq_target_allocations_user_sector UNIQUE (user_id, sector_id),

    CONSTRAINT fk_target_allocations_user
        FOREIGN KEY (user_id) REFERENCES Users (user_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,

    CONSTRAINT fk_target_allocations_sector
        FOREIGN KEY (sector_id) REFERENCES Sectors (sector_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE
);

ALTER TABLE Target_Allocations COMMENT = 'Each investor''s desired sector allocation and drift tolerance. One row per (user, sector).';

CREATE INDEX idx_target_allocations_user_id   ON Target_Allocations (user_id);
CREATE INDEX idx_target_allocations_sector_id ON Target_Allocations (sector_id);

-- Alert_Log: historical snapshot, written when a sector drifts outside tolerance.
CREATE TABLE Alert_Log (
    alert_id         INT AUTO_INCREMENT PRIMARY KEY,
    user_id          INTEGER         NOT NULL,
    sector_id        INTEGER         NOT NULL,
    target_percent   DECIMAL(5,2)    NOT NULL,
    current_percent  DECIMAL(5,2)    NOT NULL,
    drift_percent    DECIMAL(5,2)    NOT NULL,
    triggered_at     TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,
    -- When the user dismissed the alert's pop-up; NULL = not yet seen.
    seen_at          TIMESTAMP       NULL,

    CONSTRAINT fk_alert_log_user
        FOREIGN KEY (user_id) REFERENCES Users (user_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE,

    CONSTRAINT fk_alert_log_sector
        FOREIGN KEY (sector_id) REFERENCES Sectors (sector_id)
        ON DELETE RESTRICT
        ON UPDATE CASCADE
);

ALTER TABLE Alert_Log COMMENT = 'Immutable history of rebalancing alerts. Stores a point-in-time snapshot of target/current/drift so past alerts stay accurate even if Target_Allocations later changes.';

CREATE INDEX idx_alert_log_user_id   ON Alert_Log (user_id);
CREATE INDEX idx_alert_log_sector_id ON Alert_Log (sector_id);
CREATE INDEX idx_alert_log_triggered_at ON Alert_Log (triggered_at);
CREATE INDEX idx_alert_log_user_seen ON Alert_Log (user_id, seen_at);

-- Price_History: one row per price change (market-simulator tick or admin
-- edit), powering the live Market tab's per-tick change and trend line.
-- Pruned to the last 24 hours by the simulator.
CREATE TABLE Price_History (
    history_id       BIGINT AUTO_INCREMENT PRIMARY KEY,
    stock_id         INTEGER         NOT NULL,
    price            DECIMAL(15,2)   NOT NULL
                         CONSTRAINT chk_price_history_positive CHECK (price > 0),
    recorded_at      TIMESTAMP       NOT NULL DEFAULT CURRENT_TIMESTAMP,

    CONSTRAINT fk_price_history_stock
        FOREIGN KEY (stock_id) REFERENCES Stocks (stock_id)
        ON DELETE CASCADE
        ON UPDATE CASCADE
);

CREATE INDEX idx_price_history_stock_time ON Price_History (stock_id, recorded_at);
CREATE INDEX idx_price_history_recorded_at ON Price_History (recorded_at);

-- =============================================================================
-- 4. SEED DATA
-- =============================================================================

INSERT INTO Sectors (sector_name) VALUES
    ('Tech'),
    ('Banking'),
    ('Energy');

-- Two realistic dummy stocks per sector. sector_id is looked up by name
-- rather than hard-coded, so this block stays correct regardless of the
-- order the AUTO_INCREMENT counter assigned above.
INSERT INTO Stocks (ticker, company_name, sector_id, current_price) VALUES
    ('AAPL', 'Apple Inc.',               (SELECT sector_id FROM Sectors WHERE sector_name = 'Tech'),    227.50),
    ('MSFT', 'Microsoft Corporation',    (SELECT sector_id FROM Sectors WHERE sector_name = 'Tech'),    412.30),
    ('JPM',  'JPMorgan Chase & Co.',     (SELECT sector_id FROM Sectors WHERE sector_name = 'Banking'), 198.75),
    ('BAC',  'Bank of America Corp.',    (SELECT sector_id FROM Sectors WHERE sector_name = 'Banking'), 39.60),
    ('XOM',  'Exxon Mobil Corporation',  (SELECT sector_id FROM Sectors WHERE sector_name = 'Energy'),  114.20),
    ('CVX',  'Chevron Corporation',      (SELECT sector_id FROM Sectors WHERE sector_name = 'Energy'),  152.90);

-- Starting point for each stock's price history.
INSERT INTO Price_History (stock_id, price)
SELECT stock_id, current_price FROM Stocks;

-- =============================================================================
-- Sanity checks (optional — run manually after the script to verify seeding)
-- =============================================================================
-- SELECT * FROM Sectors ORDER BY sector_id;
-- SELECT s.ticker, s.company_name, sec.sector_name, s.current_price
--   FROM Stocks s JOIN Sectors sec ON sec.sector_id = s.sector_id
--   ORDER BY sec.sector_name, s.ticker;
