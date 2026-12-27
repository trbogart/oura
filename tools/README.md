# Tools

Scripts for backing up sleep data into a single folder (for example, one synced by Dropbox):

- **`copy_oscar.py`** copies CPAP data from OSCAR's backups and uncompresses it.
- **`copy_smb.py`** copies the enabled SMB data folders (AirBridge, SomnoTrace), converting
  SomnoTrace's Viatom/Wellue oximetry recordings to CSV.
- **`import_oscar.py`** starts OSCAR to import data from the enabled sources (AirBridge,
  SomnoTrace, Oura sleep staging).
- **`daily_health.ps1`** (or **`daily_health.cmd`**) runs all of the above, plus the Oura export
  (`../export_oura.py`) and sleep staging trim (`../trim_oura_sleep_phasing.py`).

The copy scripts only copy files that are new or have changed since the last run, so they are
safe to run repeatedly. They never modify or delete anything in the source folders.

## Requirements

- Python 3.9+
- [`python-dotenv`](https://pypi.org/project/python-dotenv/) (`pip install -r requirements.txt`)

## Configuration

Settings come from environment variables. The easiest way to set them is the project's `.env`
file (in the folder above this one, shared with the Oura export; it is git-ignored, since the
paths are machine-specific):

```ini
OSCAR_PROGRAM = C:\Program Files\OSCAR\OSCAR.exe
OSCAR_DATA_DIR = C:\Users\me\Documents\OSCAR_Data
OSCAR_TARGET_DIR = C:\Users\me\Dropbox\Sleep

SOMNOTRACE_ENABLED = false
SOMNOTRACE_DATA_DIR = C:\Users\me\SomnoTrace
SOMNOTRACE_TARGET_DIR = C:\Users\me\Dropbox\Sleep\SomnoTrace

AIRBRIDGE_ENABLED = true
AIRBRIDGE_DATA_DIR = C:\Users\me\AirBridge
AIRBRIDGE_TARGET_DIR = C:\Users\me\Dropbox\Sleep\AirBridge

OURA_SLEEP_STAGING_DIR = C:\Users\me\CPAP\Staging
OURA_SLEEP_STAGING_TO_OSCAR_DIR = C:\Users\me\CPAP\StagingTrimmed
OURA_SLEEP_STAGING_TO_OSCAR_ENABLED = true
OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY = 20261219
OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS = 7
```

The `*_ENABLED` variables turn each source on or off in `copy_smb.py` and `import_oscar.py`.
They accept `true`/`false` (also `1`/`0`, `yes`/`no`, `on`/`off`); unset means off. The
settings of a disabled source are not needed.

Variables already set in the environment take priority over `.env`, and command-line
arguments take priority over both.

## copy_oscar.py

Copies each machine's backup from OSCAR's data folder:

```
<source>/Profiles/<profile>/<machine>/Backup/...  ->  <target>/<machine>/...
```

The profile and `Backup` levels are dropped, and `.gz` files are uncompressed. For example:

```
<source>/Profiles/thorongil/ResMed_23253788055/Backup/STR_Backup/STR-20251218.edf.gz
  -> <target>/ResMed_23253788055/STR_Backup/STR-20251218.edf
```

If OSCAR kept both a compressed and an uncompressed copy of a file, the uncompressed one is used.

```
python tools/copy_oscar.py [-s SOURCE] [-t TARGET] [-p PROFILE] [-m MACHINE]
```

| Option            | Default             | Description                                       |
|-------------------|---------------------|---------------------------------------------------|
| `-s`, `--source`  | `$OSCAR_DATA_DIR`   | Root OSCAR data folder                            |
| `-t`, `--target`  | `$OSCAR_TARGET_DIR` | Folder to copy into                               |
| `-p`, `--profile` | all profiles        | Only copy this OSCAR profile, e.g. `thorongil`    |
| `-m`, `--machine` | all machines        | Only copy this machine, e.g. `ResMed_23253788055` |

## copy_smb.py

For each enabled source, mirrors the whole `<NAME>_DATA_DIR` folder into `<NAME>_TARGET_DIR`,
keeping its folder structure:

| Source     | Enabled by           | Folders                                          |
|------------|----------------------|--------------------------------------------------|
| AirBridge  | `AIRBRIDGE_ENABLED`  | `AIRBRIDGE_DATA_DIR` -> `AIRBRIDGE_TARGET_DIR`   |
| SomnoTrace | `SOMNOTRACE_ENABLED` | `SOMNOTRACE_DATA_DIR` -> `SOMNOTRACE_TARGET_DIR` |

AirBridge files are copied as-is. For SomnoTrace, each `OXIMETRY/**/*.bin` file (a
Viatom/Wellue oximeter recording, such as from an O2Ring) is also converted to a `.csv` next
to the copied `.bin`, in the same format that O2 Insight Pro exports:

```
Time,SpO2(%),Pulse Rate(bpm),Motion,SpO2 Reminder,PR Reminder,
"05:03:59AM Oct 25, 2026",96,71,0,0,0,
```

A CSV is regenerated only when it is missing or older than its `.bin`. Missing readings are
written the way O2 Insight Pro writes them: SpO2 `255`, pulse `65535`.

If an enabled source is misconfigured or can't be read, the other source is still copied and
the script exits with code 1.

```
python tools/copy_smb.py
```

### Known limitations

- The **SpO2 Reminder** and **PR Reminder** columns are not used and are always `0`.

### Viatom .bin format

Worked out from real recordings and checked against an O2 Insight Pro export. All integers
are little-endian.

| Part    | Size                         | Contents                                                                                                                        |
|---------|------------------------------|---------------------------------------------------------------------------------------------------------------------------------|
| Header  | 10 bytes                     | `01 03 00 00 00 00 00 00 04 00` in every file seen so far                                                                       |
| Records | 3 bytes each, one per second | SpO2 (%), pulse rate (bpm), motion. `0xFF` means no reading                                                                     |
| Trailer | 48 bytes                     | u32 checksum, magic `48 12 5A DA`, u32 start time (local time as seconds since 1970), u32 record count, then summary statistics |

## import_oscar.py

Starts OSCAR once, with an `--import` for each enabled source:

| Source     | Enabled by                            | Imports                                                                                                        |
|------------|---------------------------------------|----------------------------------------------------------------------------------------------------------------|
| AirBridge  | `AIRBRIDGE_ENABLED`                   | `--import ResMed <AIRBRIDGE_DATA_DIR>`                                                                         |
| SomnoTrace | `SOMNOTRACE_ENABLED`                  | `--import ResMed <SOMNOTRACE_DATA_DIR>`                                                                        |
|            |                                       | `--import Viatom <SOMNOTRACE_DATA_DIR>/OXIMETRY/<latest>`                                                      |
|            |                                       | `--import Zeo <SOMNOTRACE_DATA_DIR>/SOMNOSTAGE/<latest>`                                                       |
| Oura       | `OURA_SLEEP_STAGING_TO_OSCAR_ENABLED` | `--import Zeo <OURA_SLEEP_STAGING_DIR>/<day>.csv` for each day from `OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY` on (at most `OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS`) |

- `<latest>` is the most recent date-named subfolder (for example `202611`), found by sorting
  the names. If a folder has no dated subfolder, that import is left out.
- The Oura staging files are the Zeo-format `YYYYMMDD.csv` files the Oura export writes to
  `OURA_SLEEP_STAGING_DIR`. If `OURA_SLEEP_STAGING_TO_OSCAR_DIR` is set, the files are imported from
  there instead: the copies trimmed to the CPAP sessions by `../trim_oura_sleep_phasing.py`.
  If `OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS` is set (a positive whole number), only that many of
  the most recent day files are imported, after any `OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY` cutoff.
  Without either setting, the whole folder is imported
  (`--import Zeo <OURA_SLEEP_STAGING_DIR>`). If there are no files to import, that import is left out.
- If an enabled source is misconfigured (for example, its folder is missing), it is left out,
  the others are still imported, and the script exits with code 1.
- If there is nothing to import, OSCAR is not started. Otherwise the script starts OSCAR and
  exits without waiting for it to close.

```
python tools/import_oscar.py [-o OSCAR]
```

| Option          | Default          | Description   |
|-----------------|------------------|---------------|
| `-o`, `--oscar` | `$OSCAR_PROGRAM` | OSCAR program |

## daily_health.ps1

Runs the daily jobs in this order, each with its default arguments:

1. `copy_oscar.py` (today's imports are backed up tomorrow)
2. Oura export (`../export_oura.py`), which also writes the Oura sleep staging files
3. Sleep staging trim (`../trim_oura_sleep_phasing.py`)
4. `import_oscar.py`
5. `copy_smb.py`

Every script runs with the Python from the `oura` conda environment (`%USERPROFILE%\anaconda3\envs\oura\python.exe`),
from its own folder, so that relative paths such as `oura_data` resolve. If a job fails, the others still run, and the script exits with code 1 at the end. If
the Oura export writes at least one row, the file named in its last
`Exported <N> total rows to <path>` message opens right away.

`daily_health.cmd` is a double-click launcher for it. When started from File Explorer, the
window waits for a key press before it closes.

```
powershell -ExecutionPolicy Bypass -File tools\daily_health.ps1
```

## sql

SQL queries for exporting daily ResMed data from OSCAR's database:
`oscar_resmed_daily_export.sql`, and `oscar_resmed_daily_export_clipped.sql`, which clips
oximetry to the night's CPAP sessions.
