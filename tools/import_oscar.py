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
    source_default = env_path('SOMNOTRACE_DATA_DIR')
    oscar_default = env_path('OSCAR_PROGRAM')

    parser = argparse.ArgumentParser(
        description='Start OSCAR to import CPAP, oximetry and sleep stage data from a SomnoTrace folder.')
    parser.add_argument('-s', '--source', default=source_default, type=Path,
                        help=f'SomnoTrace data directory (default: $SOMNOTRACE_DATA_DIR = {source_default})')
    parser.add_argument('-o', '--oscar', default=oscar_default, type=Path,
                        help=f'OSCAR program (default: $OSCAR_PROGRAM = {oscar_default})')
    args = parser.parse_args()
    if args.source is None:
        parser.error('no source directory: pass --source or set SOMNOTRACE_DATA_DIR (environment or .env)')
    if args.oscar is None:
        parser.error('no OSCAR program: pass --oscar or set OSCAR_PROGRAM (environment or .env)')
    if not args.source.is_dir():
        parser.error(f'source directory does not exist: {args.source}')
    if not args.oscar.is_file():
        parser.error(f'OSCAR program does not exist: {args.oscar}')
    return args


def latest_subdir(folder: Path) -> Optional[Path]:
    """Return the most recent date-named (e.g. YYYYMM or YYYYMMDD) subdirectory of folder, if any."""
    if not folder.is_dir():
        return None
    subdirs = [d for d in folder.iterdir() if d.is_dir() and d.name.isdigit()]
    return max(subdirs, key=lambda d: d.name, default=None)


def oscar_import_command(oscar: Path, source: Path) -> List[str]:
    """Build the OSCAR command line that imports the CPAP, oximetry and sleep stage data."""
    command = [str(oscar), '--import', 'ResMed', str(source)]
    for loader, folder in (('Viatom', 'OXIMETRY'), ('Zeo', 'SOMNOSTAGE')):
        subdir = latest_subdir(source / folder)
        if subdir is None:
            print(f'Warning: no dated subdirectory in {source / folder}; skipping {loader} import')
        else:
            command += ['--import', loader, str(subdir)]
    return command


def main():
    args = parse_args()
    command = oscar_import_command(args.oscar, args.source)
    print('Starting OSCAR: ' + subprocess.list2cmdline(command))
    subprocess.Popen(command)  # OSCAR is a GUI app, so don't wait for it to close


if __name__ == '__main__':
    main()
