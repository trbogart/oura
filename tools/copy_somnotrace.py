import argparse
import os
import shutil
import struct
from datetime import datetime, timedelta, timezone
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
    source_default = env_path('SOMNOTRACE_DATA_DIR')
    target_default = env_path('SOMNOTRACE_TARGET_DIR')

    parser = argparse.ArgumentParser(
        description='Recursively copy new or updated Somnotrace files from <source> to <target>.')
    parser.add_argument('-s', '--source', default=source_default, type=Path,
                        help=f'Somnotrace data directory (default: $SOMNOTRACE_DATA_DIR = {source_default})')
    parser.add_argument('-t', '--target', default=target_default, type=Path,
                        help=f'Backup directory (default: $SOMNOTRACE_TARGET_DIR = {target_default})')
    args = parser.parse_args()
    if args.source is None:
        parser.error('no source directory: pass --source or set SOMNOTRACE_DATA_DIR (environment or .env)')
    if args.target is None:
        parser.error('no target directory: pass --target or set SOMNOTRACE_TARGET_DIR (environment or .env)')
    if not args.source.is_dir():
        parser.error(f'source directory does not exist: {args.source}')
    return args


def needs_copy(src: Path, dest: Path) -> bool:
    return not dest.exists() or src.stat().st_mtime > dest.stat().st_mtime


# Viatom/Wellue oximetry .bin layout (all integers little-endian):
#   10-byte header, then one 3-byte record per second: SpO2 (%), pulse rate (bpm), motion.
#   0xFF in SpO2 or pulse means no reading.
#   48-byte trailer: u32 checksum, 4-byte magic, u32 start time (local time as seconds
#   since 1970), u32 record count, then summary statistics.
VIATOM_HEADER_SIZE = 10
VIATOM_TRAILER_SIZE = 48
VIATOM_MAGIC = bytes.fromhex('48125ada')
VIATOM_RECORD_SIZE = 3
VIATOM_INVALID = 0xFF
CSV_HEADER = 'Time,SpO2(%),Pulse Rate(bpm),Motion,SpO2 Reminder,PR Reminder,'


def is_viatom_bin(file: Path, source: Path) -> bool:
    rel = file.relative_to(source)
    return rel.parts[0].upper() == 'OXIMETRY' and file.suffix.lower() == '.bin'


def format_time(t: datetime) -> str:
    """Match O2 Insight Pro, e.g. "05:03:59AM Oct 25, 2026"."""
    return f'"{t:%I:%M:%S%p} {t:%b} {t.day}, {t.year}"'


def viatom_bin_to_csv(src: Path, dest: Path) -> None:
    """Convert a Viatom/Wellue oximetry .bin file to the O2 Insight Pro CSV format."""
    data = src.read_bytes()
    body_size = len(data) - VIATOM_HEADER_SIZE - VIATOM_TRAILER_SIZE
    trailer = data[-VIATOM_TRAILER_SIZE:]
    if body_size < 0 or body_size % VIATOM_RECORD_SIZE or trailer[4:8] != VIATOM_MAGIC:
        raise ValueError(f'not a recognized Viatom oximetry file: {src}')
    start_secs, count = struct.unpack_from('<II', trailer, 8)
    if count * VIATOM_RECORD_SIZE != body_size:
        raise ValueError(f'record count {count} does not match file size: {src}')

    start = datetime(1970, 1, 1) + timedelta(seconds=start_secs)
    lines = [CSV_HEADER]
    for i in range(count):
        offset = VIATOM_HEADER_SIZE + i * VIATOM_RECORD_SIZE
        spo2, pulse, motion = data[offset:offset + VIATOM_RECORD_SIZE]
        if pulse == VIATOM_INVALID:
            pulse = 0xFFFF  # O2 Insight Pro writes a missing pulse as 65535
        lines.append(f'{format_time(start + timedelta(seconds=i))},{spo2},{pulse},{motion},0,0,')

    tmp = dest.with_name(dest.name + '.tmp')
    tmp.write_text('\n'.join(lines) + '\n', encoding='utf-8', newline='')
    tmp.replace(dest)
    shutil.copystat(src, dest)


def copy_tree(source: Path, target: Path) -> Tuple[int, int, int]:
    """Copy new or updated files from source to target, converting oximetry .bin files to CSV.

    Returns (copied, converted, skipped).
    """
    copied = 0
    converted = 0
    skipped = 0

    for file in sorted(f for f in source.rglob('*') if f.is_file()):
        dest = target / file.relative_to(source)

        if is_viatom_bin(file, source):
            csv_dest = dest.with_suffix('.csv')
            if needs_copy(file, csv_dest):
                action = 'Reconverted' if csv_dest.exists() else 'Converted'
                csv_dest.parent.mkdir(parents=True, exist_ok=True)
                try:
                    viatom_bin_to_csv(file, csv_dest)
                except ValueError as e:
                    print(f'Warning: {e}')
                else:
                    print(f'{action} {file} -> {csv_dest}')
                    converted += 1

        if not needs_copy(file, dest):
            skipped += 1
            continue

        action = 'Updated' if dest.exists() else 'Copied'
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(file, dest)
        print(f'{action} {file} -> {dest}')
        copied += 1

    return copied, converted, skipped


def main():
    args = parse_args()
    copied, converted, skipped = copy_tree(args.source, args.target)
    print(f'Done. Copied {copied} file(s), converted {converted} oximetry file(s) to CSV, '
          f'skipped {skipped} unchanged file(s).')


if __name__ == '__main__':
    main()
