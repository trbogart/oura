"""Back up the enabled SMB data folders (AirBridge, SomnoTrace) into their target folders (see README.md)."""
import argparse
import shutil
import struct
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Tuple

from datalog_env import env_enabled, env_path


def parse_args():
    parser = argparse.ArgumentParser(
        description='Recursively copy new or updated files from each source enabled by AIRBRIDGE_ENABLED and '
                    'SOMNOTRACE_ENABLED (environment or .env) from its <NAME>_DATA_DIR to its <NAME>_TARGET_DIR. '
                    'SomnoTrace oximetry .bin files are also converted to CSV.')
    return parser.parse_args()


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


def copy_tree(source: Path, target: Path, convert_oximetry: bool) -> Tuple[int, int, int]:
    """Copy new or updated files from source to target, optionally converting oximetry .bin files to CSV.

    Returns (copied, converted, skipped).
    """
    copied = 0
    converted = 0
    skipped = 0

    for file in sorted(f for f in source.rglob('*') if f.is_file()):
        dest = target / file.relative_to(source)

        if convert_oximetry and is_viatom_bin(file, source):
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


# (name, environment variable prefix, convert oximetry .bin files to CSV)
SOURCES = (
    ('AirBridge', 'AIRBRIDGE', False),
    ('SomnoTrace', 'SOMNOTRACE', True),
)


def copy_source(prefix: str, convert_oximetry: bool) -> str:
    """Copy one source; returns a summary, or raises ValueError if it is misconfigured."""
    source = env_path(f'{prefix}_DATA_DIR')
    target = env_path(f'{prefix}_TARGET_DIR')
    if source is None:
        raise ValueError(f'{prefix}_DATA_DIR is not set')
    if target is None:
        raise ValueError(f'{prefix}_TARGET_DIR is not set')
    if not source.is_dir():
        raise ValueError(f'{prefix}_DATA_DIR directory does not exist: {source}')
    copied, converted, skipped = copy_tree(source, target, convert_oximetry)
    summary = f'copied {copied} file(s), '
    if convert_oximetry:
        summary += f'converted {converted} oximetry file(s) to CSV, '
    return summary + f'skipped {skipped} unchanged file(s)'


def main():
    parse_args()
    failed = []
    for name, prefix, convert_oximetry in SOURCES:
        try:
            if not env_enabled(f'{prefix}_ENABLED'):
                print(f'{name}: disabled ({prefix}_ENABLED)')
                continue
            print(f'{name}: {copy_source(prefix, convert_oximetry)}')
        except (ValueError, OSError) as e:
            print(f'{name}: error: {e}', file=sys.stderr)
            failed.append(name)
    if failed:
        sys.exit(f'Failed: {", ".join(failed)}')


if __name__ == '__main__':
    main()
