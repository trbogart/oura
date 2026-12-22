# copy_datalog

Scripts for backing up sleep data into a single folder (for example, one synced by Dropbox):

- **`copy_oscar.py`** copies CPAP data from OSCAR's backups and uncompresses it.
- **`copy_somnotrace.py`** copies SomnoTrace data from SMB directory and converts Viatom/Wellue oximetry
  recordings to CSV.
- **`copy_airbridge.py`** copies AirBridge data from SMB directory.
- **`import_oscar_somnotrace.py`** starts OSCAR to import the latest CPAP, oximetry, and sleep staging data from
  SomnoTrace.
- **`import_oscar_airbridge.py`** starts OSCAR to import CPAP data from AirBridge.
- **`import_oscar_oura.py`** starts OSCAR to import Oura sleep staging data (Zeo-format CSV files).
- **`daily_health.ps1`** (or **`daily_health.cmd`**) runs all of the above, plus an Oura export.

The copy scripts only copy files that are new or have changed since the last run, so they are
safe to run repeatedly. They never modify or delete anything in the source folders.

## Requirements

- Python 3.9+
- Optional: [`python-dotenv`](https://pypi.org/project/python-dotenv/) for loading settings
  from a `.env` file (`pip install python-dotenv`). Without it, set the environment
  variables yourself or pass `--source` and `--target`.

## Configuration

Default folders come from environment variables. The easiest way to set them is a `.env`
file next to the scripts (it is git-ignored, since the paths are machine-specific):

```ini
OSCAR_PROGRAM = C:\Program Files\OSCAR\OSCAR.exe
OSCAR_DATA_DIR = C:\Users\me\Documents\OSCAR_Data
OSCAR_TARGET_DIR = C:\Users\me\Dropbox\Sleep

SOMNOTRACE_DATA_DIR = C:\Users\me\SomnoTrace
SOMNOTRACE_TARGET_DIR = C:\Users\me\Dropbox\Sleep\SomnoTrace

AIRBRIDGE_DATA_DIR = C:\Users\me\AirBridge
AIRBRIDGE_TARGET_DIR = C:\Users\me\Dropbox\Sleep\AirBridge
```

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
python copy_oscar.py [-s SOURCE] [-t TARGET] [-p PROFILE] [-m MACHINE]
```

| Option            | Default             | Description                                       |
|-------------------|---------------------|---------------------------------------------------|
| `-s`, `--source`  | `$OSCAR_DATA_DIR`   | Root OSCAR data folder                            |
| `-t`, `--target`  | `$OSCAR_TARGET_DIR` | Folder to copy into                               |
| `-p`, `--profile` | all profiles        | Only copy this OSCAR profile, e.g. `thorongil`    |
| `-m`, `--machine` | all machines        | Only copy this machine, e.g. `ResMed_23253788055` |

## copy_somnotrace.py

Mirrors the whole SomnoTrace folder into the target, keeping its folder structure.

Each `OXIMETRY/**/*.bin` file (a Viatom/Wellue oximeter recording, such as from an O2Ring) is
also converted to a `.csv` next to the copied `.bin`, in the same format that O2 Insight Pro
exports:

```
Time,SpO2(%),Pulse Rate(bpm),Motion,SpO2 Reminder,PR Reminder,
"05:03:59AM Oct 25, 2026",96,71,0,0,0,
```

A CSV is regenerated only when it is missing or older than its `.bin`. Missing readings are
written the way O2 Insight Pro writes them: SpO2 `255`, pulse `65535`.

```
python copy_somnotrace.py [-s SOURCE] [-t TARGET]
```

| Option           | Default                  | Description            |
|------------------|--------------------------|------------------------|
| `-s`, `--source` | `$SOMNOTRACE_DATA_DIR`   | SomnoTrace data folder |
| `-t`, `--target` | `$SOMNOTRACE_TARGET_DIR` | Folder to copy into    |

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

## copy_airbridge.py

Mirrors the whole AirBridge folder into the target, keeping its folder structure. Files are
copied as-is, with no conversion.

```
python copy_airbridge.py [-s SOURCE] [-t TARGET]
```

| Option           | Default                 | Description           |
|------------------|-------------------------|-----------------------|
| `-s`, `--source` | `$AIRBRIDGE_DATA_DIR`   | AirBridge data folder |
| `-t`, `--target` | `$AIRBRIDGE_TARGET_DIR` | Folder to copy into   |

## import_oscar_somnotrace.py

Starts OSCAR and has it import directly from the SomnoTrace data folder:

```
OSCAR --import ResMed <source>
      --import Viatom <source>/OXIMETRY/<latest>
      --import Zeo    <source>/SOMNOSTAGE/<latest>
```

`<latest>` is the most recent date-named subfolder (for example `202611`), found by sorting
the names. If a folder has no dated subfolder, that import is left out. The script starts
OSCAR and exits without waiting for it to close.

```
python import_oscar_somnotrace.py [-s SOURCE] [-o OSCAR]
```

| Option           | Default                | Description            |
|------------------|------------------------|------------------------|
| `-s`, `--source` | `$SOMNOTRACE_DATA_DIR` | SomnoTrace data folder |
| `-o`, `--oscar`  | `$OSCAR_PROGRAM`       | OSCAR program          |

## import_oscar_airbridge.py

Starts OSCAR and has it import the CPAP data directly from the AirBridge data folder:

```
OSCAR --import ResMed <source>
```

Like `import_oscar_somnotrace.py`, it starts OSCAR and exits without waiting for it to close.

```
python import_oscar_airbridge.py [-s SOURCE] [-o OSCAR]
```

| Option           | Default               | Description           |
|------------------|-----------------------|-----------------------|
| `-s`, `--source` | `$AIRBRIDGE_DATA_DIR` | AirBridge data folder |
| `-o`, `--oscar`  | `$OSCAR_PROGRAM`      | OSCAR program         |

## import_oscar_oura.py

Starts OSCAR and has it import the Oura sleep staging files (Zeo-format `YYYYMMDD.csv` files,
written by the Oura export) from the staging folder:

```
OSCAR --import Zeo <source>/<first day>.csv --import Zeo <source>/<next day>.csv ...
```

Files for days before the first day are left out. With no first day, the whole folder is
imported (`OSCAR --import Zeo <source>`). If `OURA_STAGING_DIR` is not set (and no `--source`
is given), or no files are left to import, the script does nothing. Otherwise it starts OSCAR
and exits without waiting for it to close.

```
python import_oscar_oura.py [-s SOURCE] [-f FIRST_DAY] [-o OSCAR]
```

| Option              | Default                   | Description                              |
|---------------------|---------------------------|------------------------------------------|
| `-s`, `--source`    | `$OURA_STAGING_DIR`       | Oura staging folder                      |
| `-f`, `--first-day` | `$OURA_STAGING_FIRST_DAY` | First day to import, as `YYYYMMDD`       |
| `-o`, `--oscar`     | `$OSCAR_PROGRAM`          | OSCAR program                            |

## daily_health.ps1

Runs the daily jobs in this order, each with its default arguments:

1. `import_oscar_airbridge.py`
2. `import_oscar_somnotrace.py`
3. Oura export (`../oura/main.py`)
4. `copy_airbridge.py`
5. `copy_somnotrace.py`
6. `copy_oscar.py`

Every script runs with the Python from the `oura` conda environment (`%USERPROFILE%\anaconda3\envs\oura\python.exe`),
from its own folder so that its `.env` is
found. If a job fails, the others still run, and the script exits with code 1 at the end. If
the Oura export writes at least one row, `oura.csv` opens right away.

`daily_health.cmd` is a double-click launcher for it. When started from File Explorer, the
window waits for a key press before it closes.

```
powershell -ExecutionPolicy Bypass -File daily_health.ps1
```
