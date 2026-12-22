import argparse
import os
import subprocess
from pathlib import Path
from typing import List, Optional

try:
    from dotenv import load_dotenv
except ImportError:  # python-dotenv is optional; real environment variables still work
    load_dotenv = None


def env_path(name: str) -> Optional[Path]:
    value = os.environ.get(name)
    return Path(value) if value else None


def parse_args():
    if load_dotenv:
        load_dotenv(Path(__file__).with_name('.env'))
    source_default = env_path('OURA_STAGING_DIR')
    oscar_default = env_path('OSCAR_PROGRAM')
    first_day_default = os.environ.get('OURA_STAGING_FIRST_DAY') or None

    parser = argparse.ArgumentParser(
        description='Start OSCAR to import Oura sleep stages (Zeo-format CSV files) from a staging folder.')
    parser.add_argument('-s', '--source', default=source_default, type=Path,
                        help=f'Oura staging directory (default: $OURA_STAGING_DIR = {source_default})')
    parser.add_argument('-f', '--first-day', default=first_day_default,
                        help=f'Ignore files for days before this YYYYMMDD '
                             f'(default: $OURA_STAGING_FIRST_DAY = {first_day_default})')
    parser.add_argument('-o', '--oscar', default=oscar_default, type=Path,
                        help=f'OSCAR program (default: $OSCAR_PROGRAM = {oscar_default})')
    args = parser.parse_args()
    if args.source is None:
        return args  # nothing to import; main() says so
    if args.first_day is not None and not (len(args.first_day) == 8 and args.first_day.isdigit()):
        parser.error(f'first day must be YYYYMMDD: {args.first_day}')
    if args.oscar is None:
        parser.error('no OSCAR program: pass --oscar or set OSCAR_PROGRAM (environment or .env)')
    if not args.source.is_dir():
        parser.error(f'source directory does not exist: {args.source}')
    if not args.oscar.is_file():
        parser.error(f'OSCAR program does not exist: {args.oscar}')
    return args


def staged_files(source: Path, first_day: Optional[str]) -> List[Path]:
    """Return the YYYYMMDD.csv files in source for first_day or later, oldest first."""
    files = [f for f in source.glob('*.csv')
             if f.is_file() and len(f.stem) == 8 and f.stem.isdigit()]
    if first_day:
        files = [f for f in files if f.stem >= first_day]
    return sorted(files, key=lambda f: f.stem)


def oscar_import_command(oscar: Path, source: Path, first_day: Optional[str]) -> List[str]:
    """Build the OSCAR command line that imports the sleep stage files (empty if there are none)."""
    if not first_day:
        return [str(oscar), '--import', 'Zeo', str(source)] if staged_files(source, None) else []
    command = [str(oscar)]
    for f in staged_files(source, first_day):
        command += ['--import', 'Zeo', str(f)]
    return command if len(command) > 1 else []


def main():
    args = parse_args()
    if args.source is None:
        print('OURA_STAGING_DIR is not set; nothing to import')
        return
    command = oscar_import_command(args.oscar, args.source, args.first_day)
    if not command:
        since = f' from {args.first_day} on' if args.first_day else ''
        print(f'No sleep stage files{since} in {args.source}; nothing to import')
        return
    print('Starting OSCAR: ' + subprocess.list2cmdline(command))
    subprocess.Popen(command)  # OSCAR is a GUI app, so don't wait for it to close


if __name__ == '__main__':
    main()
