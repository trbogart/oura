# Personal Oura exporter

## Description

Exports the following fields to a CSV file:

- Date
- Readiness Score
- Sleep Score
- Lowest Resting HR
- Average HRV
- SpO2 (%)
- Breathing Disturbance Index
- Sleep Efficiency (%)
- Restless Periods
- Respiratory Rate
- Activity Score
- Time in Bed (min)
- Sleep Time (min)
- Latency (min)
- Awake Time (min)
- Deep Sleep (min)
- REM Sleep (min)

Dates are written as mm/dd/yyyy; existing CSV dates may be
either yyyy-mm-dd or mm/dd/yyyy.

If a sleep staging directory is configured, also writes each sleep session's
30-second hypnogram (`sleep_phase_30_sec`) as a Zeo-format CSV, which OSCAR can import.
There is one file per OSCAR (noon-to-noon) day, `<dir>/<YYYYMMDD>.csv`, with one row per
session in start order. Sessions shorter than 30 minutes are skipped.

Days with no file are written. Existing day files are left alone, except the most recent one,
which gets any new sessions (such as a nap) added. With `--force`, every day in the date range
is rewritten, with fetched sessions replacing rows that have the same start time. Staging is
handled separately from the CSV, so either one can be filled in while the other is already
up to date.

By default retrieves the last 30 days, ignoring days
that already have complete data in the CSV.

This behavior can be overridden using

- `-f` or `--file` - set the CSV file to use (default `oura.csv`)
- `-n` or `--num_days` - set the number of days to include relative to end date (default is 30)
- `-s` or `--start_date` - sets the start date in yyyy-mm-dd or mm/dd/yyyy format (overrides `--num_days`)
- `-e` or `--end_date` - sets the inclusive end date in yyyy-mm-dd or mm/dd/yyyy format (default today)
- `--force` - ignore existing data (CSV and sleep staging days)
- `--sleep_staging_dir` - base directory for sleep staging files (default `SLEEP_STAGING_DIR` in `.env`)
- `--exclude_empty` - exclude days with no data in CSV file
- `--debug` - print the raw sleep API response for the most recent day and exit

## Instructions

1. Create application and credentials on http://developer.ouraring.com
2. Set redirect URI to http://localhost:8080/callback
3. Create `.env` file with `CLIENT_ID` and `CLIENT_SECRET` variables
4. Install Python and create VM
5. Run `pip install -r requirements.txt` in VM
6. Run `python main.py`