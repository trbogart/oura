"""Start OSCAR to import the data from every enabled source (see README.md)."""
import argparse
import os
import subprocess
import sys
from pathlib import Path
from typing import List, Optional

from datalog_env import env_enabled, env_path


class SourceError(Exception):
    """An enabled source that can't be imported."""


def parse_args():
    oscar_default = env_path('OSCAR_PROGRAM')
    parser = argparse.ArgumentParser(
        description='Start OSCAR to import CPAP, oximetry and sleep stage data from the sources enabled by '
                    'AIRBRIDGE_ENABLED, SOMNOTRACE_ENABLED and OURA_SLEEP_STAGING_TO_OSCAR_ENABLED (environment or .env).')
    parser.add_argument('-o', '--oscar', default=oscar_default, type=Path,
                        help=f'OSCAR program (default: $OSCAR_PROGRAM = {oscar_default})')
    args = parser.parse_args()
    if args.oscar is None:
        parser.error('no OSCAR program: pass --oscar or set OSCAR_PROGRAM (environment or .env)')
    if not args.oscar.is_file():
        parser.error(f'OSCAR program does not exist: {args.oscar}')
    return args


def source_dir(name: str) -> Path:
    """Return the existing directory in environment variable name."""
    path = env_path(name)
    if path is None:
        raise SourceError(f'{name} is not set')
    if not path.is_dir():
        raise SourceError(f'{name} directory does not exist: {path}')
    return path


def latest_subdir(folder: Path) -> Optional[Path]:
    """Return the most recent date-named (e.g. YYYYMM or YYYYMMDD) subdirectory of folder, if any."""
    if not folder.is_dir():
        return None
    subdirs = [d for d in folder.iterdir() if d.is_dir() and d.name.isdigit()]
    return max(subdirs, key=lambda d: d.name, default=None)


def airbridge_imports() -> List[str]:
    """CPAP data from AirBridge."""
    return ['--import', 'ResMed', str(source_dir('AIRBRIDGE_DATA_DIR'))]


def somnotrace_imports() -> List[str]:
    """CPAP data, plus the latest oximetry and sleep stages, from SomnoTrace."""
    source = source_dir('SOMNOTRACE_DATA_DIR')
    imports = ['--import', 'ResMed', str(source)]
    for loader, folder in (('Viatom', 'OXIMETRY'), ('Zeo', 'SOMNOSTAGE')):
        subdir = latest_subdir(source / folder)
        if subdir is None:
            print(f'Warning: no dated subdirectory in {source / folder}; skipping {loader} import')
        else:
            imports += ['--import', loader, str(subdir)]
    return imports


def oura_staged_files(source: Path, first_day: Optional[str], max_days: Optional[int] = None) -> List[Path]:
    """Return the YYYYMMDD.csv files in source for first_day or later, oldest first, keeping only the
    most recent max_days of them if max_days is given."""
    files = [f for f in source.glob('*.csv') if f.is_file() and len(f.stem) == 8 and f.stem.isdigit()]
    if first_day:
        files = [f for f in files if f.stem >= first_day]
    files = sorted(files, key=lambda f: f.stem)
    if max_days is not None:
        files = files[-max_days:]
    return files


def oura_max_days() -> Optional[int]:
    """OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS as a positive integer, or None if not set."""
    name = 'OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS'
    value = os.environ.get(name, '').strip()
    if not value:
        return None
    if not value.isdigit() or int(value) < 1:
        raise SourceError(f'{name} must be a positive whole number, not {value!r}')
    return int(value)


def oura_imports() -> List[str]:
    """Oura sleep stages (Zeo-format CSV files) from the staging folder, from OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY on,
    limited to the most recent OURA_SLEEP_STAGING_TO_OSCAR_MAX_DAYS days."""
    # The Oura export's OURA_SLEEP_STAGING_DIR, unless OURA_SLEEP_STAGING_TO_OSCAR_DIR overrides it.
    override = 'OURA_SLEEP_STAGING_TO_OSCAR_DIR'
    source = source_dir(override if os.environ.get(override) else 'OURA_SLEEP_STAGING_DIR')
    first_day = os.environ.get('OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY') or None
    if first_day is not None and not (len(first_day) == 8 and first_day.isdigit()):
        raise SourceError(f'OURA_SLEEP_STAGING_TO_OSCAR_FIRST_DAY must be YYYYMMDD, not {first_day!r}')
    max_days = oura_max_days()
    files = oura_staged_files(source, first_day, max_days)
    if not files:
        since = f' from {first_day} on' if first_day else ''
        print(f'No Oura sleep stage files{since} in {source}; skipping Oura import')
        return []
    if not first_day and max_days is None:
        return ['--import', 'Zeo', str(source)]
    imports = []
    for f in files:
        imports += ['--import', 'Zeo', str(f)]
    return imports


SOURCES = (
    ('AirBridge', 'AIRBRIDGE_ENABLED', airbridge_imports),
    ('SomnoTrace', 'SOMNOTRACE_ENABLED', somnotrace_imports),
    ('Oura', 'OURA_SLEEP_STAGING_TO_OSCAR_ENABLED', oura_imports),
)


def main():
    args = parse_args()
    imports = []
    failed = []
    for name, flag, source_imports in SOURCES:
        try:
            if not env_enabled(flag):
                print(f'{name}: disabled ({flag})')
                continue
            imports += source_imports()
        except (SourceError, ValueError) as e:
            print(f'{name}: error: {e}', file=sys.stderr)
            failed.append(name)

    if imports:
        command = [str(args.oscar)] + imports
        print('Starting OSCAR: ' + subprocess.list2cmdline(command))
        subprocess.Popen(command)  # OSCAR is a GUI app, so don't wait for it to close
    else:
        print('Nothing to import')
    if failed:
        sys.exit(f'Failed: {", ".join(failed)}')


if __name__ == '__main__':
    main()
