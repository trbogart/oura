# copy_datalog

Scripts for backing up sleep data into a single folder (for example, one synced by Dropbox):

- **`copy_oscar.py`** copies CPAP data from OSCAR's backups and uncompresses it.
- **`copy_somnotrace.py`** copies SomnoTrace data and converts Viatom/Wellue oximetry
  recordings to CSV.
- **`import_oscar.py`** starts OSCAR to import the latest SomnoTrace data.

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
OSCAR_PROGRAM=C:\Program Files\OSCAR\OSCAR.exe
OSCAR_DATA_DIR=C:\Users\me\Documents\OSCAR_Data
OSCAR_TARGET_DIR=C:\Users\me\Dropbox\Sleep

SOMNOTRACE_DATA_DIR=C:\Users\me\SomnoTrace
SOMNOTRACE_TARGET_DIR=C:\Users\me\Dropbox\Sleep\SomnoTrace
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

| Option | Default | Description |
| --- | --- | --- |
| `-s`, `--source` | `$OSCAR_DATA_DIR` | Root OSCAR data folder |
| `-t`, `--target` | `$OSCAR_TARGET_DIR` | Folder to copy into |
| `-p`, `--profile` | all profiles | Only copy this OSCAR profile, e.g. `thorongil` |
| `-m`, `--machine` | all machines | Only copy this machine, e.g. `ResMed_23253788055` |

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

| Option | Default | Description |
| --- | --- | --- |
| `-s`, `--source` | `$SOMNOTRACE_DATA_DIR` | SomnoTrace data folder |
| `-t`, `--target` | `$SOMNOTRACE_TARGET_DIR` | Folder to copy into |

### Known limitations

- The **SpO2 Reminder** and **PR Reminder** columns are not used and are always `0`.

### Viatom .bin format

Worked out from real recordings and checked against an O2 Insight Pro export. All integers
are little-endian.

| Part | Size | Contents |
| --- | --- | --- |
| Header | 10 bytes | `01 03 00 00 00 00 00 00 04 00` in every file seen so far |
| Records | 3 bytes each, one per second | SpO2 (%), pulse rate (bpm), motion. `0xFF` means no reading |
| Trailer | 48 bytes | u32 checksum, magic `48 12 5A DA`, u32 start time (local time as seconds since 1970), u32 record count, then summary statistics |

## import_oscar.py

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
python import_oscar.py [-s SOURCE] [-o OSCAR]
```

| Option | Default | Description |
| --- | --- | --- |
| `-s`, `--source` | `$SOMNOTRACE_DATA_DIR` | SomnoTrace data folder |
| `-o`, `--oscar` | `$OSCAR_PROGRAM` | OSCAR program |
