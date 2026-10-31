import argparse
import gzip
import os
import shutil
from pathlib import Path
from typing import Iterator, Optional, Tuple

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
    source_default = env_path('OSCAR_DATA_DIR')
    target_default = env_path('OSCAR_TARGET_DIR')

    parser = argparse.ArgumentParser(
        description='Copy OSCAR machine backups from <source>/Profiles/<profile>/<machine>/Backup '
                    'to <target>/<machine>, uncompressing .gz files.')
    parser.add_argument('-s', '--source', default=source_default, type=Path,
                        help=f'Root OSCAR data directory (default: $OSCAR_DATA_DIR = {source_default})')
    parser.add_argument('-t', '--target', default=target_default, type=Path,
                        help=f'Root backup directory (default: $OSCAR_TARGET_DIR ={target_default})')
    parser.add_argument('-p', '--profile',
                        help='Profile name to copy (default: all profiles)')
    parser.add_argument('-m', '--machine',
                        help='Machine to copy, e.g. ResMed_23253788055 (default: all machines)')
    args = parser.parse_args()
    if args.source is None:
        parser.error('no source directory: pass --source or set OSCAR_DATA_DIR (environment or .env)')
    if args.target is None:
        parser.error('no target directory: pass --target or set OSCAR_TARGET_DIR (environment or .env)')
    return args


def iter_backup_dirs(source: Path, profile: Optional[str], machine: Optional[str]) -> Iterator[Tuple[str, Path]]:
    """Yield (machine name, Backup dir) for each matching profile/machine."""
    for backup_dir in sorted((source / 'Profiles').glob(f'{profile or "*"}/{machine or "*"}/Backup')):
        if backup_dir.is_dir():
            yield backup_dir.parent.name, backup_dir


def is_gz(file: Path) -> bool:
    return file.suffix.lower() == '.gz'


def needs_copy(src: Path, dest: Path) -> bool:
    return not dest.exists() or src.stat().st_mtime > dest.stat().st_mtime


def copy_backup(backup_dir: Path, dest_root: Path) -> Tuple[int, int, int]:
    """Mirror backup_dir into dest_root, uncompressing .gz files. Returns (copied, uncompressed, skipped)."""
    copied = 0
    uncompressed = 0
    skipped = 0

    for file in sorted(f for f in backup_dir.rglob('*') if f.is_file()):
        rel = file.relative_to(backup_dir)
        gz = is_gz(file)
        if gz:
            # Prefer an uncompressed copy if OSCAR also kept one.
            if file.with_suffix('').exists():
                continue
            rel = rel.with_suffix('')
        dest = dest_root / rel

        if not needs_copy(file, dest):
            skipped += 1
            continue

        action = 'Updated' if dest.exists() else ('Unzipped' if gz else 'Copied')
        dest.parent.mkdir(parents=True, exist_ok=True)
        if gz:
            uncompressed += 1
            with gzip.open(file, 'rb') as src_f, open(dest, 'wb') as dst_f:
                shutil.copyfileobj(src_f, dst_f)
            shutil.copystat(file, dest)
        else:
            shutil.copy2(file, dest)
        print(f'{action} {file} -> {dest}')
        copied += 1

    return copied, uncompressed, skipped


def main():
    args = parse_args()
    total_copied = 0
    total_skipped = 0
    found = False

    for machine, backup_dir in iter_backup_dirs(args.source, args.profile, args.machine):
        found = True
        copied, uncompressed, skipped = copy_backup(backup_dir, args.target / machine)
        print(f'{machine}: copied {copied} file(s) ({uncompressed} compressed), skipped {skipped} unchanged file(s).')
        total_copied += copied
        total_skipped += skipped

    if not found:
        print(f'Warning: no Backup directories found under {args.source / "Profiles"} '
              f'for profile={args.profile or "*"}, machine={args.machine or "*"}.')
        return

    print(f'Done. Copied {total_copied} file(s), skipped {total_skipped} unchanged file(s).')


if __name__ == '__main__':
    main()
