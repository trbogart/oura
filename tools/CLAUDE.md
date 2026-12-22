# copy_oscar

Script to copy CPAP data files from an OSCAR backup.

Recursively copy <source_dir>/Profiles/<profile>/<machine>/Backup to
<target_dir>/<machine>, creating directories and uncompressing as needed.

Args:

- source - root OSCAR data directory, default is OSCAR_DATA_DIR environment variable (may set in .env)
- target - root backup directory, default is OSCAR_TARGET_DIR environment variable (may set in .env)
- profile - profile to copy (e.g. thorongil), default is to copy all profiles
- machine - machine to copy (e.g. ResMed_23253788055), default is to copy all machines

For example
`C:\Users\trbog\Dropbox\Documents\OSCAR20_Data\Profiles\thorongil\ResMed_23253788055\Backup\STR_Backup\STR-20251218.edf.gz`
should get uncompressed to
`C:\Users\trbog\Dropbox\Documents\Sleep\ResMed_23253788055\STR_Backup\STR-20251218.edf`

Note that profile and "Backup" are dropped in destination path.

Never modify source data from OSCAR.

Overwrite existing files if updated more recently.

Use modern path handling.

# copy_smb

For each source enabled by AIRBRIDGE_ENABLED / SOMNOTRACE_ENABLED, recursively copy new or updated files
from <NAME>_DATA_DIR to <NAME>_TARGET_DIR.

For SomnoTrace, OXIMETRY/*.bin files are converted from the Viatom/Wellue binary format to the csv format

Example headers: Time SpO2(%)    Pulse Rate(bpm)    Motion SpO2 Reminder PR Reminder

The bin file is still copied. The csv file will be created if it doesn't exist or is outdated.


# import_oscar

Start OSCAR once with an --import for each source enabled by AIRBRIDGE_ENABLED, SOMNOTRACE_ENABLED and
OURA_SLEEP_STAGING_TO_OSCAR_ENABLED. Oura imports the Zeo-format YYYYMMDD.csv files in OURA_SLEEP_STAGING_DIR (or OURA_SLEEP_STAGING_TO_OSCAR_DIR if set), ignoring days
before OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY if defined, and only the most recent
OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS day files if defined.

# Common

python-dotenv is required; settings are loaded by datalog_env.py from the project's .env (the parent folder).
