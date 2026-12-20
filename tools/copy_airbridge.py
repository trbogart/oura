import argparse
import os
import shutil
from pathlib import Path
from typing import Optional, Tuple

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
    source_default = env_path('AIRBRIDGE_DATA_DIR')
    target_default = env_path('AIRBRIDGE_TARGET_DIR')

    parser = argparse.ArgumentParser(
        description='Recursively copy new or updated AirBridge files from <source> to <target>.')
    parser.add_argument('-s', '--source', default=source_default, type=Path,
                        help=f'AirBridge data directory (default: $AIRBRIDGE_DATA_DIR = {source_default})')
    parser.add_argument('-t', '--target', default=target_default, type=Path,
                        help=f'Backup directory (default: $AIRBRIDGE_TARGET_DIR = {target_default})')
    args = parser.parse_args()
    if args.source is None:
        parser.error('no source directory: pass --source or set AIRBRIDGE_DATA_DIR (environment or .env)')
    if args.target is None:
        parser.error('no target directory: pass --target or set AIRBRIDGE_TARGET_DIR (environment or .env)')
    if not args.source.is_dir():
        parser.error(f'source directory does not exist: {args.source}')
    return args


def needs_copy(src: Path, dest: Path) -> bool:
    return not dest.exists() or src.stat().st_mtime > dest.stat().st_mtime


def copy_tree(source: Path, target: Path) -> Tuple[int, int]:
    """Copy new or updated files from source to target.

    Returns (copied, skipped).
    """
    copied = 0
    skipped = 0

    for file in sorted(f for f in source.rglob('*') if f.is_file()):
        dest = target / file.relative_to(source)

        if not needs_copy(file, dest):
            skipped += 1
            continue

        action = 'Updated' if dest.exists() else 'Copied'
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, dest)
        print(f'{action} {file} -> {dest}')
        copied += 1

    return copied, skipped


def main():
    args = parse_args()
    copied, skipped = copy_tree(args.source, args.target)
    print(f'Done. Copied {copied} file(s), skipped {skipped} unchanged file(s).')


if __name__ == '__main__':
    main()
