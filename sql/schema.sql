-- =====================================================================
-- schema.sql  (SQLite - runs as-is in this project)
-- Star schema: 1 fact table + 3 dimensions
--   dim_date (1) --< fact_tickets >-- (1) dim_priority
--                         |
--                         >-- (1) dim_agent
-- Category, channel and requester_dept are kept on the fact table as
-- "degenerate" attributes (they have no extra descriptive columns).
-- =====================================================================
DROP TABLE IF EXISTS fact_tickets;
DROP TABLE IF EXISTS dim_priority;
DROP TABLE IF EXISTS dim_agent;
DROP TABLE IF EXISTS dim_date;

CREATE TABLE dim_priority (
    priority       TEXT PRIMARY KEY,
    priority_rank  INTEGER NOT NULL,
    sla_hours      INTEGER NOT NULL
);

CREATE TABLE dim_agent (
    agent_id    TEXT PRIMARY KEY,
    agent_name  TEXT NOT NULL,
    team        TEXT NOT NULL
);

CREATE TABLE dim_date (
    date_key     TEXT PRIMARY KEY,      -- 'YYYY-MM-DD'
    year         INTEGER,
    month_num    INTEGER,
    month_name   TEXT,
    day_name     TEXT,
    day_of_week  INTEGER,               -- 0 = Monday
    is_weekend   INTEGER
);

CREATE TABLE fact_tickets (
    ticket_id         TEXT PRIMARY KEY,
    created_at        TEXT NOT NULL,    -- 'YYYY-MM-DD HH:MM:SS'
    closed_at         TEXT,             -- NULL = still open
    created_date      TEXT NOT NULL REFERENCES dim_date(date_key),
    created_month     TEXT NOT NULL,    -- 'YYYY-MM'
    created_dow       INTEGER,
    created_hour      INTEGER,
    is_weekend        INTEGER,
    priority          TEXT NOT NULL REFERENCES dim_priority(priority),
    category          TEXT NOT NULL,
    channel           TEXT,
    agent_id          TEXT NOT NULL REFERENCES dim_agent(agent_id),
    requester_dept    TEXT,
    reopen_count      INTEGER,
    is_reopened       INTEGER,
    satisfaction      REAL,
    is_open           INTEGER NOT NULL,
    resolution_hours  REAL,             -- NULL while open
    sla_hours         INTEGER,
    sla_breached      INTEGER           -- NULL while open, else 0/1
);
CREATE INDEX ix_fact_month    ON fact_tickets(created_month);
CREATE INDEX ix_fact_category ON fact_tickets(category);
CREATE INDEX ix_fact_agent    ON fact_tickets(agent_id);

/* =====================================================================
   ORACLE VERSION (for your viva / lab) - same design, Oracle types.
   Load CSVs with SQL*Loader or SQL Developer's Import Data wizard.

   CREATE TABLE dim_priority (
       priority      VARCHAR2(10) PRIMARY KEY,
       priority_rank NUMBER(1)    NOT NULL,
       sla_hours     NUMBER(4)    NOT NULL
   );
   CREATE TABLE dim_agent (
       agent_id   VARCHAR2(6)  PRIMARY KEY,
       agent_name VARCHAR2(60) NOT NULL,
       team       VARCHAR2(30) NOT NULL
   );
   CREATE TABLE fact_tickets (
       ticket_id        VARCHAR2(12) PRIMARY KEY,
       created_at       TIMESTAMP    NOT NULL,
       closed_at        TIMESTAMP,
       priority         VARCHAR2(10) NOT NULL REFERENCES dim_priority(priority),
       category         VARCHAR2(20) NOT NULL,
       channel          VARCHAR2(10),
       agent_id         VARCHAR2(6)  NOT NULL REFERENCES dim_agent(agent_id),
       requester_dept   VARCHAR2(20),
       reopen_count     NUMBER(2),
       satisfaction     NUMBER(1),
       is_open          NUMBER(1)    NOT NULL,
       resolution_hours NUMBER(10,2),
       sla_hours        NUMBER(4),
       sla_breached     NUMBER(1)
   );
   (Oracle: TEXT->VARCHAR2, REAL->NUMBER, no AUTOINCREMENT; date strings
    must be loaded with TO_TIMESTAMP(col,'YYYY-MM-DD HH24:MI:SS').)
   ===================================================================== */
