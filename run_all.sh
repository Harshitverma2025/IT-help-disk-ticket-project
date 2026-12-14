#!/usr/bin/env bash
# Runs the whole pipeline from scratch. Usage: bash run_all.sh
set -e
python src/generate_data.py      # 1. synthetic raw data -> data/raw/
python src/clean_data.py         # 2. clean + quality log -> data/clean/, reports/data_quality_log.csv
python src/load_and_query.py     # 3. SQLite load + 14 SQL queries + SQL-vs-pandas reconciliation
python src/analyze.py            # 4. KPIs, figures, Excel workbook, 20-ticket hand-check, report
# Optional: recalculate Excel formulas so values are cached (needs LibreOffice):
#   soffice --headless --convert-to xlsx --outdir reports reports/helpdesk_analysis.xlsx
python tests/test_pipeline.py    # 5. automated tests -> reports/test_results.csv
python src/analyze.py --report   # 6. rebuild report so it shows the test results
