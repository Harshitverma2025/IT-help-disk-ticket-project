-- =====================================================================
-- queries.sql  - each block starts with "-- name: <id>" (parsed by
-- src/load_and_query.py). SQLite syntax is executed; the ORACLE note
-- under each query shows the syntax change you would make in Oracle.
-- KPI rule: resolution & SLA metrics use CLOSED tickets only (is_open = 0).
-- =====================================================================

-- name: q01_overview
-- Headline counts.  ORACLE: identical.
SELECT COUNT(*)                                   AS total_tickets,
       SUM(CASE WHEN is_open = 0 THEN 1 ELSE 0 END) AS closed_tickets,
       SUM(is_open)                               AS open_tickets
FROM fact_tickets;

-- name: q02_resolution_and_sla
-- Average resolution hours and SLA breach % (closed tickets).
-- ORACLE: identical (ROUND/AVG/SUM/COUNT are standard).
SELECT ROUND(AVG(resolution_hours), 2)               AS avg_resolution_hours,
       SUM(sla_breached)                              AS sla_breaches,
       COUNT(*)                                       AS closed_tickets,
       ROUND(100.0 * SUM(sla_breached) / COUNT(*), 2) AS sla_breach_pct
FROM fact_tickets
WHERE is_open = 0;

-- name: q03_by_priority
-- Tickets, avg resolution and SLA breach % by priority (join to dimension).
-- ORACLE: identical.
SELECT p.priority_rank, f.priority, p.sla_hours,
       COUNT(*)                                         AS tickets,
       ROUND(AVG(f.resolution_hours), 2)                AS avg_resolution_hours,
       SUM(f.sla_breached)                              AS breaches,
       ROUND(100.0 * SUM(f.sla_breached) / COUNT(*), 2) AS sla_breach_pct
FROM fact_tickets f
JOIN dim_priority p ON p.priority = f.priority
WHERE f.is_open = 0
GROUP BY p.priority_rank, f.priority, p.sla_hours
ORDER BY p.priority_rank;

-- name: q04_by_category
-- Category performance, worst breach rate first.
-- ORACLE: identical.
SELECT category,
       COUNT(*)                                         AS tickets,
       ROUND(AVG(resolution_hours), 2)                  AS avg_resolution_hours,
       SUM(sla_breached)                                AS breaches,
       ROUND(100.0 * SUM(sla_breached) / COUNT(*), 2)   AS sla_breach_pct
FROM fact_tickets
WHERE is_open = 0
GROUP BY category
ORDER BY sla_breach_pct DESC;

-- name: q05_monthly_trend
-- Monthly volume, breach %, month-over-month change (LAG) and 3-month
-- moving average (window frame).
-- ORACLE: identical window syntax. Month text could come from
--         TO_CHAR(created_at,'YYYY-MM') instead of the stored column.
SELECT created_month,
       COUNT(*)                                          AS tickets,
       ROUND(100.0 * SUM(sla_breached) / SUM(1 - is_open), 2) AS sla_breach_pct,
       COUNT(*) - LAG(COUNT(*)) OVER (ORDER BY created_month)  AS mom_change,
       ROUND(AVG(COUNT(*)) OVER (ORDER BY created_month
             ROWS BETWEEN 2 PRECEDING AND CURRENT ROW), 1)     AS tickets_3m_moving_avg
FROM fact_tickets
GROUP BY created_month
ORDER BY created_month;

-- name: q06_cumulative_tickets
-- Running total of tickets by month (SUM OVER).  ORACLE: identical.
SELECT created_month,
       COUNT(*) AS tickets,
       SUM(COUNT(*)) OVER (ORDER BY created_month) AS cumulative_tickets
FROM fact_tickets
GROUP BY created_month
ORDER BY created_month;

-- name: q07_agent_ranking
-- Rank agents by average resolution time using RANK() and DENSE_RANK().
-- Only agents with >= 50 closed tickets, excluding the Unassigned bucket.
-- ORACLE: identical (RANK/DENSE_RANK are native).
SELECT a.agent_name, a.team, COUNT(*) AS closed_tickets,
       ROUND(AVG(f.resolution_hours), 2) AS avg_resolution_hours,
       ROUND(100.0 * SUM(f.sla_breached) / COUNT(*), 2) AS sla_breach_pct,
       RANK()       OVER (ORDER BY AVG(f.resolution_hours)) AS speed_rank,
       DENSE_RANK() OVER (ORDER BY ROUND(100.0 * SUM(f.sla_breached) / COUNT(*), 2)) AS breach_dense_rank
FROM fact_tickets f
JOIN dim_agent a ON a.agent_id = f.agent_id
WHERE f.is_open = 0 AND f.agent_id <> 'A000'
GROUP BY a.agent_name, a.team
HAVING COUNT(*) >= 50
ORDER BY speed_rank;

-- name: q08_weekend_vs_weekday
-- Conditional aggregation by created day type.  ORACLE: identical.
SELECT CASE WHEN is_weekend = 1 THEN 'Weekend' ELSE 'Weekday' END AS day_type,
       COUNT(*)                                         AS tickets,
       ROUND(AVG(resolution_hours), 2)                  AS avg_resolution_hours,
       ROUND(100.0 * SUM(sla_breached) / COUNT(*), 2)   AS sla_breach_pct
FROM fact_tickets
WHERE is_open = 0
GROUP BY is_weekend
ORDER BY is_weekend;

-- name: q09_reopened
-- Reopened tickets (reopen_count > 0) vs not.  ORACLE: identical.
SELECT CASE WHEN is_reopened = 1 THEN 'Reopened' ELSE 'Not reopened' END AS ticket_type,
       COUNT(*)                                         AS tickets,
       ROUND(AVG(resolution_hours), 2)                  AS avg_resolution_hours,
       ROUND(100.0 * SUM(sla_breached) / COUNT(*), 2)   AS sla_breach_pct
FROM fact_tickets
WHERE is_open = 0
GROUP BY is_reopened;

-- name: q10_hour_dow_heatmap
-- Ticket volume by day-of-week x hour (feeds the heatmap).
-- ORACLE: day/hour via TO_CHAR(created_at,'D') and EXTRACT(HOUR FROM created_at).
SELECT created_dow, created_hour, COUNT(*) AS tickets
FROM fact_tickets
GROUP BY created_dow, created_hour
ORDER BY created_dow, created_hour;

-- name: q11_channel
-- Volume, resolution and satisfaction by channel.  AVG ignores NULL scores.
-- ORACLE: identical.
SELECT channel,
       COUNT(*)                          AS tickets,
       ROUND(AVG(resolution_hours), 2)   AS avg_resolution_hours,
       ROUND(AVG(satisfaction), 2)       AS avg_satisfaction
FROM fact_tickets
GROUP BY channel
ORDER BY tickets DESC;

-- name: q12_sla_breach_hours_check
-- Re-derive the breach flag from raw columns to prove the stored flag is
-- consistent (must return 0 mismatches).
-- ORACLE: replace julianday difference with (closed_at - created_at)*24
--         on TIMESTAMP columns, or EXTRACT(DAY...) arithmetic.
SELECT COUNT(*) AS mismatched_rows
FROM fact_tickets
WHERE is_open = 0
  AND sla_breached <> CASE WHEN (julianday(closed_at) - julianday(created_at)) * 24 > sla_hours
                           THEN 1 ELSE 0 END;

-- name: q13_open_tickets_by_priority
-- Backlog still open at the cut-off.  ORACLE: identical.
SELECT priority, COUNT(*) AS open_tickets
FROM fact_tickets
WHERE is_open = 1
GROUP BY priority
ORDER BY CASE priority WHEN 'Critical' THEN 1 WHEN 'High' THEN 2 WHEN 'Medium' THEN 3 ELSE 4 END;

-- name: q14_view_sla_summary
-- Reusable view (CREATE VIEW). ORACLE: CREATE OR REPLACE VIEW ... (no IF NOT EXISTS).
DROP VIEW IF EXISTS vw_sla_by_category_priority;
CREATE VIEW vw_sla_by_category_priority AS
SELECT category, priority, COUNT(*) AS tickets,
       ROUND(100.0 * SUM(sla_breached) / COUNT(*), 2) AS sla_breach_pct
FROM fact_tickets WHERE is_open = 0
GROUP BY category, priority;
