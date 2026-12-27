# Personal Oura exporter

## Description

Exports the following fields to CSV files:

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

By default, rows are written to monthly files `oura_data/YYYY/oura_YYYYMM.csv`; with `--file`,
everything goes to that one file. Each file is written as soon as its data is fetched. A file only
spans its first to last day with data: days without data are written as empty rows only when they
fall between days with data, and a file with no data at all is not written. For each file that
changes, `Exported <N> total rows to <path>` is printed.

Dates are written as mm/dd/yyyy; existing CSV dates may be
either yyyy-mm-dd or mm/dd/yyyy.

Sleep fields come from each Oura day's overnight sleep. The main session is the day's
`long_sleep`; if there is none (Oura sometimes types a short night as `sleep` or `late_nap`), it is
the longest session of at least 2 hours starting between 6 PM the evening before and 6 AM.
Otherwise the sleep fields are left blank, so naps never stand in for a missing night. Sessions
within 2 hours before or after the main session are added, so a night split by a long awakening
is counted in full; an earlier session must also be at least 60% asleep and not an Oura `rest` or
`late_nap`, to exclude dozes before bed. Sessions shorter than 30 minutes are ignored.

When a night has more than one session, durations and restless periods are summed (gaps between
sessions are not counted as time in bed), each gap counts as one awakening, lowest HR is the minimum, average HR, HRV
and respiratory rate are weighted by sleep time, and latency comes from the longest session.
Score, SpO2, activity and temperature fields are Oura's daily values; an SpO2 or activity score of
0 (Oura's value when there is no data) is left blank.

If a sleep staging directory is configured, also writes each sleep session's
30-second hypnogram (`sleep_phase_30_sec`) as a Zeo-format CSV, which OSCAR can import.
There is one file per OSCAR (noon-to-noon) day, `<dir>/<YYYYMMDD>.csv`, with one row per
session in start order. The same overnight sessions are written as for the CSV.

Days with no file are written. Existing day files are left alone, except the most recent one,
which gets any new sessions (such as the rest of a split night) added. With `--force`, every day file in the date range
is rebuilt from scratch (and removed if the night has no overnight sleep). Staging is
handled separately from the CSV, so either one can be filled in while the other is already
up to date.

By default retrieves the last 30 days, ignoring days
that already have complete data in the CSV, except the most recent complete day, which is
always refetched in case a later sleep session was added.

This behavior can be overridden using

- `-f` or `--file` - export everything to this single CSV file instead of monthly files
- `-o` or `--output_dir` - directory for monthly files (default `oura_data`)
- `-n` or `--num_days` - set the number of days to include relative to end date (default is 30)
- `-s` or `--start_date` - sets the start date in yyyy-mm-dd or mm/dd/yyyy format (overrides `--num_days`)
- `-e` or `--end_date` - sets the inclusive end date in yyyy-mm-dd or mm/dd/yyyy format (default today)
- `--force` - ignore existing data (CSV and sleep staging days)
- `--sleep_staging_dir` - base directory for sleep staging files (default `OURA_SLEEP_STAGING_DIR` in `.env`)
- `--debug` - print the raw sleep API response for the most recent day and exit

## Instructions

1. Create application and credentials on http://developer.ouraring.com
2. Set redirect URI to http://localhost:8080/callback
3. Create `.env` file with `OURA_CLIENT_ID` and `OURA_CLIENT_SECRET` variables
4. Install Python and create VM
5. Run `pip install -r requirements.txt` in VM
6. Run `python export_oura.py`

## Trimming sleep staging to CPAP sessions

`python trim_oura_sleep_phasing.py`, run after `export_oura.py`, writes a copy of each sleep staging
file in `OURA_SLEEP_STAGING_DIR` to `OURA_SLEEP_STAGING_TO_OSCAR_DIR`, trimmed to the CPAP sessions
plus 5 minutes on each side. It does nothing if `OURA_SLEEP_STAGING_TO_OSCAR_DIR` is not set.

CPAP session times are read from ResMed's summary file, `AIRBRIDGE_DATA_DIR/STR.edf`, to the minute.
Unlike the detailed `DATALOG` files, it includes sessions recorded while AirBridge was off. Nights
with no `DATALOG/YYYYMMDD` folder at all (such as those before AirBridge was used) are skipped. Nothing is
trimmed unless `AIRBRIDGE_ENABLED` is true. (SomnoTrace does its own sleep staging.) Sessions shorter than
20 minutes (such as mask tests) are ignored. Each remaining session gets its own row, with the totals
recalculated; if the gap between two is too short for both margins, they meet in the middle.

Every file is checked on each run and rewritten if the result changed, so CPAP data that arrives late
is picked up. Days without matching CPAP sessions are not written, but a trimmed file that already
exists is kept.

- `-m` or `--margin` - minutes to keep before and after each CPAP session (default
  `OURA_SLEEP_STAGING_TRIM_MARGIN_MINUTES` in `.env`, or 5)
- `-l` or `--min_session` - ignore CPAP sessions shorter than this many minutes, before adding
  the margin (default `OURA_SLEEP_STAGING_TRIM_MIN_SESSION_MINUTES` in `.env`, or 20)

## Tools

The `tools` folder has scripts for backing up CPAP, oximetry and sleep staging data and importing
it into OSCAR, plus `daily_health.ps1`, which runs them together with the Oura export. See
[tools/README.md](tools/README.md).

## Tests

Run `python -m unittest discover tests` from the project root. The tests use an in-memory fake of
the Oura API, so they need no network access or credentials.

To also check the sleep staging output against known-good Zeo files (such as SomnoTrace's
`SOMNOSTAGE` folder), set `ZEO_REFERENCE_DIR` to that folder; the test is skipped otherwise.
