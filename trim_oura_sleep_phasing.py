"""Trim the Oura sleep staging files to the AirBridge CPAP sessions, for import into OSCAR (see README.md).

Run after export_oura.py. The original staging files are never modified.
"""
import csv
import os
import re
import struct
import sys
from argparse import ArgumentParser, ArgumentTypeError
from datetime import datetime, timedelta
from pathlib import Path

from export_oura import oscar_day, read_zeo_rows, write_zeo_rows, zeo_row
from tools.datalog_env import env_enabled, env_path

default_margin_minutes = 5  # staging kept before and after each CPAP session
default_min_session_minutes = 20  # CPAP sessions shorter than this are ignored

EPOCH = timedelta(seconds=30)
ZEO_TIME_FORMAT = '%Y-%m-%d %H:%M:%S'

Interval = tuple[datetime, datetime]


def read_cpap_sessions(str_path: Path) -> list[Interval]:
    """Read the CPAP sessions, in order, from a ResMed summary file (STR.edf).

    It has one record per noon-to-noon day, with up to 10 mask on and mask off times in minutes after noon. Unlike
    the detailed DATALOG files, it includes sessions recorded while AirBridge was off.
    """
    data = str_path.read_bytes()
    try:
        header_size, signal_count = int(data[184:192]), int(data[252:256])

        def signal_fields(offset: int, width: int) -> list[str]:
            start = 256 + signal_count * offset
            return [data[start + i * width:start + (i + 1) * width].decode('latin-1').strip()
                    for i in range(signal_count)]

        labels = signal_fields(0, 16)
        sample_counts = [int(count) for count in signal_fields(216, 8)]
        # 16-bit samples, whose stored values are the actual values for these signals
        columns = {label: slice(sum(sample_counts[:i]), sum(sample_counts[:i + 1])) for i, label in enumerate(labels)}
        date_column, on_column, off_column = columns['Date'], columns['MaskOn'], columns['MaskOff']
        record = struct.Struct(f'<{sum(sample_counts)}h')
        records = [record.unpack_from(data, offset)
                   for offset in range(header_size, len(data) - record.size + 1, record.size)]
    except (KeyError, ValueError, struct.error) as e:
        raise ValueError(f'invalid ResMed summary file {str_path}: {e!r}') from e

    sessions = []
    for values in records:
        noon = datetime(1970, 1, 1, 12) + timedelta(days=values[date_column][0])
        for mask_on, mask_off in zip(values[on_column], values[off_column]):
            if 0 <= mask_on < mask_off:  # unused entries are -1
                sessions.append((noon + timedelta(minutes=mask_on), noon + timedelta(minutes=mask_off)))
    return sorted(sessions)


def drop_nights_without_datalog(sessions: list[Interval], datalog_dir: Path) -> list[Interval]:
    """Drop sessions on (noon-to-noon) days with no DATALOG folder, such as those from before AirBridge was used."""
    return [(start, end) for start, end in sessions if (datalog_dir / f'{oscar_day(start):%Y%m%d}').is_dir()]


def drop_short_sessions(sessions: list[Interval], min_length: timedelta) -> list[Interval]:
    """Drop sessions shorter than min_length (such as mask tests)."""
    return [(start, end) for start, end in sessions if end - start >= min_length]


def add_margin(sessions: list[Interval], margin: timedelta) -> list[Interval]:
    """Extend ordered sessions by margin on both sides.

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
    parser = ArgumentParser(description='Trim Oura sleep staging files to the AirBridge CPAP sessions')
    parser.add_argument('-m', '--margin', type=parse_minutes, default=margin_default,
                        help='Minutes of staging to keep before and after each CPAP session '
                             f'(default $OURA_SLEEP_STAGING_TRIM_MARGIN_MINUTES or {default_margin_minutes})')
    parser.add_argument('-l', '--min_session', type=parse_minutes, default=min_session_default,
                        help='Ignore CPAP sessions shorter than this many minutes '
                             f'(default $OURA_SLEEP_STAGING_TRIM_MIN_SESSION_MINUTES or {default_min_session_minutes})')
    args = parser.parse_args()

    try:
        enabled = env_enabled('AIRBRIDGE_ENABLED')
    except ValueError as e:
        sys.exit(f'Error: {e}')
    if not enabled:
        print('AirBridge is disabled (AIRBRIDGE_ENABLED); not trimming sleep staging')
        return
    target = env_path('OURA_SLEEP_STAGING_TO_OSCAR_DIR')
    if target is None:
        print('OURA_SLEEP_STAGING_TO_OSCAR_DIR is not set; not trimming sleep staging')
        return
    source = env_path('OURA_SLEEP_STAGING_DIR')
    if source is None or not source.is_dir():
        sys.exit(f'Error: OURA_SLEEP_STAGING_DIR is not set or does not exist: {source}')
    if source.resolve() == target.resolve():
        sys.exit('Error: OURA_SLEEP_STAGING_TO_OSCAR_DIR must be different from OURA_SLEEP_STAGING_DIR')
    data_dir = env_path('AIRBRIDGE_DATA_DIR')
    if data_dir is None:
        sys.exit('Error: AIRBRIDGE_DATA_DIR is not set')
    datalog_dir = data_dir / 'DATALOG'
    if not datalog_dir.is_dir():
        sys.exit(f'Error: AIRBRIDGE_DATA_DIR has no DATALOG directory: {data_dir}')
    try:
        sessions = read_cpap_sessions(data_dir / 'STR.edf')
    except (OSError, ValueError) as e:
        sys.exit(f'Error: {e}')

    sessions = drop_short_sessions(drop_nights_without_datalog(sessions, datalog_dir), args.min_session)
    trim_staging(source, target, add_margin(sessions, args.margin))


if __name__ == '__main__':
    main()
