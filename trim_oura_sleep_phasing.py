"""Trim the Oura sleep staging files to the CPAP sessions, for import into OSCAR (see README.md).

Run after export_oura.py. The original staging files are never modified.
"""
import csv
import os
import re
import sys
from argparse import ArgumentParser, ArgumentTypeError
from datetime import datetime, timedelta
from pathlib import Path

from export_oura import read_zeo_rows, write_zeo_rows, zeo_row
from tools.datalog_env import env_enabled, env_path

default_margin_minutes = 5  # staging kept before and after each CPAP session
default_min_session_minutes = 20  # CPAP sessions shorter than this are ignored

EPOCH = timedelta(seconds=30)
ZEO_TIME_FORMAT = '%Y-%m-%d %H:%M:%S'

Interval = tuple[datetime, datetime]


def read_edf_interval(path: Path) -> Interval | None:
    """Read the local start and end times from an EDF file's header, or None if it holds no data."""
    with open(path, 'rb') as f:
        header = f.read(256)
    if len(header) < 256:
        raise ValueError('incomplete EDF header')
    start = datetime.strptime(header[168:184].decode('ascii'), '%d.%m.%y%H.%M.%S')
    records, seconds = int(header[236:244]), float(header[244:252])
    if records <= 0:  # mask never on (0), or still being recorded (-1)
        return None
    return start, start + timedelta(seconds=records * seconds)


def read_cpap_sessions(data_dir: Path) -> list[Interval]:
    """Read the CPAP sessions in a ResMed data folder: one per flow (BRP) file."""
    sessions = []
    for path in sorted((data_dir / 'DATALOG').rglob('*_BRP.edf')):
        try:
            session = read_edf_interval(path)
        except (OSError, ValueError) as e:
            print(f'Warning: skipping {path}: {e}', file=sys.stderr)
            continue
        if session:
            sessions.append(session)
    return sessions


def merge_overlapping(sessions: list[Interval]) -> list[Interval]:
    """Merge sessions that overlap (the same night read from two sources), returning them in order.

    Sessions with any gap between them stay separate.
    """
    merged: list[Interval] = []
    for start, end in sorted(sessions):
        if merged and start < merged[-1][1]:
            merged[-1] = merged[-1][0], max(merged[-1][1], end)
        else:
            merged.append((start, end))
    return merged


def drop_short_sessions(sessions: list[Interval], min_length: timedelta) -> list[Interval]:
    """Drop sessions shorter than min_length (such as mask tests)."""
    return [(start, end) for start, end in sessions if end - start >= min_length]


def add_margin(sessions: list[Interval], margin: timedelta) -> list[Interval]:
    """Extend ordered, separate sessions by margin on both sides.

    Where two margins would overlap, they meet in the middle of the gap, so no staging is included twice.
    """
    windows = [(start - margin, end + margin) for start, end in sessions]
    for i in range(1, len(windows)):
        if windows[i][0] < windows[i - 1][1]:
            middle = sessions[i - 1][1] + (sessions[i][0] - sessions[i - 1][1]) / 2
            windows[i - 1] = windows[i - 1][0], middle
            windows[i] = middle, windows[i][1]
    return windows


def trim_zeo_row(row: str, windows: list[Interval]) -> dict[str, str]:
    """Split a Zeo-format row into one row per window it overlaps, keyed by Start of Night.

    Only whole 30-second epochs inside a window are kept, and the totals are recalculated from them.
    """
    fields = next(csv.reader([row]))
    night_start = datetime.strptime(fields[0], ZEO_TIME_FORMAT)
    detailed = [int(stage) for stage in fields[11].split()]

    rows = {}
    for window_start, window_end in windows:
        first = max(0, -((night_start - window_start) // EPOCH))  # rounded up
        last = min(len(detailed), (window_end - night_start) // EPOCH)  # rounded down, exclusive
        if first < last:
            start, end = night_start + first * EPOCH, night_start + last * EPOCH
            rows[start.strftime(ZEO_TIME_FORMAT)] = zeo_row(start, end, detailed[first:last])
    return rows


def trim_staging(source: Path, target: Path, windows: list[Interval]):
    """Write a trimmed copy of each YYYYMMDD.csv file in source to target, if new or changed.

    Days with no staging during CPAP sessions are not written (an existing trimmed file is left alone).
    """
    files = sorted(f for f in source.glob('*.csv') if re.fullmatch(r'\d{8}', f.stem))
    written = skipped = 0
    for path in files:
        rows: dict[str, str] = {}
        for row in read_zeo_rows(str(path)).values():
            rows |= trim_zeo_row(row, windows)
        if not rows:
            skipped += 1
            continue
        trimmed = target / path.name
        if trimmed.exists() and read_zeo_rows(str(trimmed)) == rows:
            continue
        target.mkdir(parents=True, exist_ok=True)
        write_zeo_rows(str(trimmed), rows)
        written += 1
        print(f'Wrote {len(rows)} trimmed sleep staging sessions to {trimmed}')
    print(f'Trimmed sleep staging: {written} files written, {len(files) - written - skipped} up to date, '
          f'{skipped} without matching CPAP sessions')


def cpap_data_dirs() -> list[Path]:
    """Return the data folder of each enabled CPAP source."""
    dirs = []
    for name in ('AIRBRIDGE', 'SOMNOTRACE'):
        if not env_enabled(f'{name}_ENABLED'):
            continue
        path = env_path(f'{name}_DATA_DIR')
        if path is None:
            raise ValueError(f'{name}_DATA_DIR is not set')
        if not (path / 'DATALOG').is_dir():
            raise ValueError(f'{name}_DATA_DIR has no DATALOG directory: {path}')
        dirs.append(path)
    if not dirs:
        raise ValueError('no CPAP source: set AIRBRIDGE_ENABLED or SOMNOTRACE_ENABLED')
    return dirs


def parse_minutes(value: str) -> timedelta:
    try:
        minutes = float(value)
        if 0 <= minutes <= 24 * 60:
            return timedelta(minutes=minutes)
    except ValueError:
        pass
    raise ArgumentTypeError(f'must be a number of minutes from 0 to 1440, not {value!r}')


def main():
    # String defaults (from the environment) are validated by parse_minutes too
    margin_default = os.getenv('OURA_SLEEP_STAGING_TRIM_MARGIN_MINUTES') or str(default_margin_minutes)
    min_session_default = os.getenv('OURA_SLEEP_STAGING_TRIM_MIN_SESSION_MINUTES') or str(default_min_session_minutes)
    parser = ArgumentParser(description='Trim Oura sleep staging files to the CPAP sessions')
    parser.add_argument('-m', '--margin', type=parse_minutes, default=margin_default,
                        help='Minutes of staging to keep before and after each CPAP session '
                             f'(default $OURA_SLEEP_STAGING_TRIM_MARGIN_MINUTES or {default_margin_minutes})')
    parser.add_argument('-l', '--min_session', type=parse_minutes, default=min_session_default,
                        help='Ignore CPAP sessions shorter than this many minutes '
                             f'(default $OURA_SLEEP_STAGING_TRIM_MIN_SESSION_MINUTES or {default_min_session_minutes})')
    args = parser.parse_args()

    target = env_path('OURA_SLEEP_STAGING_TO_OSCAR_DIR')
    if target is None:
        print('OURA_SLEEP_STAGING_TO_OSCAR_DIR is not set; not trimming sleep staging')
        return
    source = env_path('OURA_SLEEP_STAGING_DIR')
    if source is None or not source.is_dir():
        sys.exit(f'Error: OURA_SLEEP_STAGING_DIR is not set or does not exist: {source}')
    if source.resolve() == target.resolve():
        sys.exit('Error: OURA_SLEEP_STAGING_TO_OSCAR_DIR must be different from OURA_SLEEP_STAGING_DIR')
    try:
        data_dirs = cpap_data_dirs()
    except ValueError as e:
        sys.exit(f'Error: {e}')

    sessions = [s for data_dir in data_dirs for s in read_cpap_sessions(data_dir)]
    sessions = merge_overlapping(drop_short_sessions(sessions, args.min_session))
    trim_staging(source, target, add_margin(sessions, args.margin))


if __name__ == '__main__':
    main()
