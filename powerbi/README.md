# Power BI Desktop build guide (build the `.pbix` yourself - ~60-90 minutes)

A `.pbix` file can only be created inside Power BI Desktop (Windows), so it is not in this repo.
Save yours as `powerbi/helpdesk_dashboard.pbix`. Every number on the dashboard must match
`reports/kpis.json` (see step 7).

## 1. Load data (Home > Get data > Text/CSV)
Import these four files from `data/clean/`:

| File | Table name to use | Role |
|---|---|---|
| tickets_clean.csv | `tickets_clean` | Fact |
| dim_date.csv | `dim_date` | Dimension |
| dim_priority.csv | `dim_priority` | Dimension |
| dim_agent.csv | `dim_agent` | Dimension |

**Power Query fixes (Transform data):**
* `dim_date[date_key]` -> Data type **Date**; duplicate the column and name it `date` (keep `date_key` as Date too).
* `tickets_clean[created_date]` -> **Date**. `created_at`, `closed_at` -> **Date/Time**.
* `tickets_clean[sla_breached]`, `[is_open]`, `[is_weekend]`, `[is_reopened]` -> **Whole number**.
* Leave `sla_breached` blank for open tickets (do NOT replace nulls with 0).
* Model view > right-click `dim_date` > **Mark as date table** > column `date_key`.

## 2. Relationships (Model view) - all many-to-one, single direction
* `tickets_clean[created_date]` -> `dim_date[date_key]`
* `tickets_clean[priority]`    -> `dim_priority[priority]`
* `tickets_clean[agent_id]`    -> `dim_agent[agent_id]`

Sort `dim_date[month_name]` by `month_num`, and `dim_priority[priority]` by `priority_rank`.

## 3. DAX measures (Modeling > New measure; put them in a table called `_Measures`)
```DAX
Total Tickets       = COUNTROWS ( tickets_clean )
Closed Tickets      = CALCULATE ( [Total Tickets], tickets_clean[is_open] = 0 )
Open Tickets        = CALCULATE ( [Total Tickets], tickets_clean[is_open] = 1 )

Avg Resolution Hours =
    CALCULATE ( AVERAGE ( tickets_clean[resolution_hours] ), tickets_clean[is_open] = 0 )

Median Resolution Hours =
    CALCULATE ( MEDIAN ( tickets_clean[resolution_hours] ), tickets_clean[is_open] = 0 )

P90 Resolution Hours =
    CALCULATE ( PERCENTILE.INC ( tickets_clean[resolution_hours], 0.9 ), tickets_clean[is_open] = 0 )

SLA Breaches =
    CALCULATE ( SUM ( tickets_clean[sla_breached] ), tickets_clean[is_open] = 0 )

SLA Breach %     = DIVIDE ( [SLA Breaches], [Closed Tickets] )
SLA Compliance % = 1 - [SLA Breach %]

Reopen Rate %    = DIVIDE ( SUM ( tickets_clean[is_reopened] ), [Total Tickets] )
Avg Satisfaction = AVERAGE ( tickets_clean[satisfaction] )

Weekend Share % =
    DIVIDE ( CALCULATE ( [Total Tickets], tickets_clean[is_weekend] = 1 ), [Total Tickets] )

Tickets Prev Month = CALCULATE ( [Total Tickets], DATEADD ( dim_date[date_key], -1, MONTH ) )
Tickets MoM %      = DIVIDE ( [Total Tickets] - [Tickets Prev Month], [Tickets Prev Month] )

Tickets Cumulative YTD = TOTALYTD ( [Total Tickets], dim_date[date_key] )

Agent Speed Rank =
    VAR _min = 50
    RETURN IF ( [Closed Tickets] >= _min,
                RANKX ( FILTER ( ALL ( dim_agent[agent_name] ), [Closed Tickets] >= _min ),
                        [Avg Resolution Hours], , ASC ) )

SLA Breach Colour =       -- use in Conditional formatting > Font colour > Field value
    IF ( [SLA Breach %] > CALCULATE ( [SLA Breach %], ALL ( tickets_clean ) ), "#C44E52", "#55A868" )
```
Format: counts `#,0`; hours `0.00`; percentages `0.00%`.

## 4. Pages and visuals
**Page 1 - Executive summary**
* 6 KPI cards: Total Tickets, Open Tickets, Avg Resolution Hours, SLA Breach %, Reopen Rate %, Avg Satisfaction
* Clustered column: `dim_priority[priority]` x SLA Breach % (sorted by priority_rank)
* Bar: `category` x SLA Breach % (sort descending)
* Line + column: `dim_date[month_name]` x Total Tickets (columns) and SLA Breach % (line)

**Page 2 - Time patterns**
* Matrix (heatmap): rows `created_dow`, columns `created_hour`, values Total Tickets, background colour scale
* Line: Tickets Cumulative YTD
* Clustered bar: Weekday vs Weekend (`is_weekend`) x SLA Breach %

**Page 3 - Agents and channels**
* Table: agent_name, team, Closed Tickets, Avg Resolution Hours, SLA Breach %, Agent Speed Rank
* Donut/bar: `channel` x Total Tickets
* Clustered column: reopened vs not x SLA Breach %

## 5. Slicers (>= 3 required; put on every page, sync them)
`dim_date[month_name]`, `dim_priority[priority]`, `tickets_clean[category]`, `dim_agent[team]`, `tickets_clean[channel]`.

## 6. Drill-down
* Page 1 column chart: add hierarchy `dim_date[year] > month_name`, turn on drill mode.
* Page 1 category bar: Category -> Priority drill (add `priority` under the category field).
* Right-click any bar > **Drill through** to a hidden "Ticket detail" page listing ticket_id, created_at, closed_at, resolution_hours.

## 7. Reconcile before you submit (acceptance criterion: totals match source)
Clear all slicers, then confirm:
| Dashboard card | Must equal |
|---|---|
| Total Tickets | `total_tickets` in `reports/kpis.json` |
| Closed / Open Tickets | `closed_tickets` / `open_tickets` |
| Avg Resolution Hours | `avg_resolution_hours` (2 d.p.) |
| SLA Breach % | `sla_breach_pct` |
Also compare to the `KPIs` sheet in `reports/helpdesk_analysis.xlsx`. Screenshot the comparison for your report.

## 8. Deliverables to finish yourself
Save `.pbix`; export 3 page screenshots to `reports/figures/powerbi_*.png`; record a 3-5 minute demo video
(problem -> pipeline -> dashboard -> one insight -> limitations); push everything to a GitHub repo.
