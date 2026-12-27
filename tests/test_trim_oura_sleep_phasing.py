"""Unit tests for trim_oura_sleep_phasing.py. Run from the project root: python -m unittest discover tests"""
import contextlib
import csv
import io
import os
import struct
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

import trim_oura_sleep_phasing as trim
from export_oura import read_zeo_rows, write_zeo_rows, zeo_row


def at(time: str, day: int = 20) -> datetime:
    return datetime.fromisoformat(f'2026-12-{day:02} {time}')


def minutes(n: float) -> timedelta:
    return timedelta(minutes=n)


def write_str(data_dir: Path, *sessions: tuple[datetime, int]):
    """Write an STR.edf with these sessions, given as start time and length in minutes."""
    days: dict[int, list[tuple[int, int]]] = {}
    for start, length in sessions:
        since_epoch = start - datetime(1970, 1, 1, 12)
        mask_on = since_epoch.seconds // 60
        days.setdefault(since_epoch.days, []).append((mask_on, mask_on + length))
    signals = (('Date', 1), ('MaskOn', 10), ('MaskOff', 10), ('Other', 3))
    header = (f'{"":184}{256 * (len(signals) + 1):<8}{"":44}{len(days):<8}{86400:<8}{len(signals):<4}'
              + ''.join(f'{label:16}' for label, _ in signals) + ' ' * 200 * len(signals)
              + ''.join(f'{count:<8}' for _, count in signals) + ' ' * 32 * len(signals))
    data = header.encode('ascii')
    for day, times in sorted(days.items()):
        times = times + [(-1, -1)] * (10 - len(times))
        data += struct.pack('<24h', day, *(on for on, _ in times), *(off for _, off in times), 7, 8, 9)
    data_dir.mkdir(exist_ok=True)
    (data_dir / 'STR.edf').write_bytes(data)


def staging_row(start: datetime, detailed: list[int]) -> str:
    return zeo_row(start, start + len(detailed) * trim.EPOCH, detailed)


class CpapSessionTest(unittest.TestCase):
    def read(self, *sessions: tuple[datetime, int]) -> list[trim.Interval]:
        with tempfile.TemporaryDirectory() as tmp:
            write_str(Path(tmp), *sessions)
            return trim.read_cpap_sessions(Path(tmp) / 'STR.edf')

    def test_reads_sessions_on_both_sides_of_midnight_and_noon(self):
        self.assertEqual([(at('11:00'), at('11:30')), (at('12:00'), at('13:00')), (at('21:55'), at('01:26', 21)),
                          (at('01:42', 21), at('06:00', 21))],
                         self.read((at('11:00'), 30), (at('12:00'), 60), (at('21:55'), 211), (at('01:42', 21), 258)))

    def test_skips_empty_and_unfinished_sessions(self):
        unfinished = -1 - 14 * 60  # stored as a mask off time of -1
        self.assertEqual([(at('01:00'), at('02:00'))],
                         self.read((at('01:00'), 60), (at('01:30', 21), 0), (at('02:00', 22), unfinished)))

    def test_invalid_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'STR.edf'
            for content in (b'', b'0' * 100, b' ' * 1000):
                path.write_bytes(content)
                with self.assertRaises(ValueError):
                    trim.read_cpap_sessions(path)

    def test_margins_meet_in_the_middle_of_a_short_gap(self):
        windows = trim.add_margin([(at('01:00'), at('02:00')), (at('02:08'), at('03:00'))], minutes(5))
        self.assertEqual([(at('00:55'), at('02:04')), (at('02:04'), at('03:05'))], windows)


class TrimRowTest(unittest.TestCase):
    def test_trims_both_ends_and_recalculates_totals(self):
        row = staging_row(at('01:00'), [1] * 20 + [3] * 40 + [4] * 20 + [1] * 40)
        rows = trim.trim_zeo_row(row, [(at('01:05'), at('01:45'))])
        self.assertEqual(['2026-12-20 01:05:00'], list(rows))
        fields = next(csv.reader(rows.values()))
        self.assertEqual('2026-12-20 01:45:00', fields[1])
        self.assertEqual(' '.join(['1'] * 10 + ['3'] * 40 + ['4'] * 20 + ['1'] * 10), fields[11])
        self.assertEqual(['10', '0', '20', '10'], fields[5:9])

    def test_only_whole_epochs_inside_window(self):
        row = staging_row(at('01:00'), [1, 2, 3, 4, 3, 2])
        rows = trim.trim_zeo_row(row, [(at('01:00:10'), at('01:02:10'))])
        fields = next(csv.reader([rows['2026-12-20 01:00:30']]))
        self.assertEqual('2 3 4', fields[11])

    def test_window_covering_row_leaves_it_unchanged(self):
        row = staging_row(at('01:00'), [1, 3, 4, 2] * 30)
        self.assertEqual({'2026-12-20 01:00:00': row}, trim.trim_zeo_row(row, [(at('00:00'), at('09:00'))]))

    def test_splits_per_window_and_ignores_others(self):
        row = staging_row(at('01:00'), [3] * 240)
        windows = [(at('00:00'), at('00:30')), (at('00:50'), at('01:30')), (at('02:00'), at('02:30')),
                   (at('03:00'), at('04:00'))]
        self.assertEqual(['2026-12-20 01:00:00', '2026-12-20 02:00:00'], list(trim.trim_zeo_row(row, windows)))


class MainTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.source, self.target, self.cpap = root / 'staging', root / 'trimmed', root / 'cpap'
        self.source.mkdir()
        self.row = staging_row(at('00:00'), [3] * 960)
        write_zeo_rows(str(self.source / '20261219.csv'), {'2026-12-20 00:00:00': self.row})
        write_str(self.cpap, (at('01:00'), 60))
        (self.cpap / 'DATALOG' / '20261219').mkdir(parents=True)
        self.env = {'OURA_SLEEP_STAGING_DIR': str(self.source), 'OURA_SLEEP_STAGING_TO_OSCAR_DIR': str(self.target),
                    'AIRBRIDGE_ENABLED': 'true', 'AIRBRIDGE_DATA_DIR': str(self.cpap)}

    def run_main(self, *args: str, **env: str) -> str:
        out = io.StringIO()
        with (mock.patch.dict(os.environ, self.env | env, clear=True), mock.patch('sys.argv', ['trim', *args]),
              contextlib.redirect_stdout(out)):
            trim.main()
        return out.getvalue()

    def spans(self) -> list[tuple[str, str]]:
        rows = read_zeo_rows(str(self.target / '20261219.csv')).values()
        return [(r.split(',')[0][11:], r.split(',')[1][11:]) for r in rows]

    def test_default_margin_and_source_untouched(self):
        self.run_main()
        self.assertEqual([('00:55:00', '02:05:00')], self.spans())
        self.assertEqual([self.row], list(read_zeo_rows(str(self.source / '20261219.csv')).values()))

    def test_margin_from_environment_and_argument(self):
        self.run_main(OURA_SLEEP_STAGING_TRIM_MARGIN_MINUTES='10')
        self.assertEqual([('00:50:00', '02:10:00')], self.spans())
        self.run_main('-m', '0', OURA_SLEEP_STAGING_TRIM_MARGIN_MINUTES='10')
        self.assertEqual([('01:00:00', '02:00:00')], self.spans())

    def test_later_cpap_session_is_added_and_rerun_is_up_to_date(self):
        self.run_main()
        write_str(self.cpap, (at('01:00'), 60), (at('03:00'), 30))
        self.run_main()
        self.assertEqual([('00:55:00', '02:05:00'), ('02:55:00', '03:35:00')], self.spans())
        self.assertIn('0 files written, 1 up to date', self.run_main())

    def test_short_sessions_are_dropped(self):
        write_str(self.cpap, (at('01:00'), 60),
                  (at('03:00'), 19),  # too short, even though the margins would make it 29 minutes
                  (at('04:00'), 10),  # too short, although close to the next one
                  (at('04:12'), 20))
        self.run_main()
        self.assertEqual([('00:55:00', '02:05:00'), ('04:07:00', '04:37:00')], self.spans())
        self.run_main('-l', '19')
        self.assertEqual(3, len(self.spans()))
        self.run_main(OURA_SLEEP_STAGING_TRIM_MIN_SESSION_MINUTES='30')
        self.assertEqual([('00:55:00', '02:05:00')], self.spans())

    def test_day_without_cpap_is_not_written(self):
        write_zeo_rows(str(self.source / '20261221.csv'),
                       {'2026-12-22 00:00:00': staging_row(at('00:00', 22), [3] * 100)})
        self.assertIn('1 without matching CPAP', self.run_main())
        self.assertFalse((self.target / '20261221.csv').exists())

    def test_night_without_datalog_folder_is_skipped(self):
        write_zeo_rows(str(self.source / '20261220.csv'),
                       {'2026-12-20 22:00:00': staging_row(at('22:00'), [3] * 960)})
        write_str(self.cpap, (at('01:00'), 60), (at('23:00'), 60), (at('01:00', 21), 60))
        self.run_main()
        self.assertEqual(['20261219.csv'], [p.name for p in self.target.iterdir()])
        (self.cpap / 'DATALOG' / '20261220').mkdir()
        self.run_main()
        self.assertEqual(2, len(read_zeo_rows(str(self.target / '20261220.csv'))))

    def test_missing_datalog(self):
        (self.cpap / 'DATALOG' / '20261219').rmdir()
        (self.cpap / 'DATALOG').rmdir()
        with self.assertRaises(SystemExit):
            self.run_main()

    def test_refuses_to_overwrite_source(self):
        with self.assertRaises(SystemExit):
            self.run_main(OURA_SLEEP_STAGING_TO_OSCAR_DIR=str(self.source))

    def test_does_nothing_without_airbridge(self):
        self.assertIn('not trimming', self.run_main(AIRBRIDGE_ENABLED='false', SOMNOTRACE_ENABLED='true'))
        self.assertFalse(self.target.exists())

    def test_missing_summary_file(self):
        (self.cpap / 'STR.edf').unlink()
        with self.assertRaises(SystemExit):
            self.run_main()

    def test_does_nothing_without_target(self):
        self.assertIn('not trimming', self.run_main(OURA_SLEEP_STAGING_TO_OSCAR_DIR=''))


if __name__ == '__main__':
    unittest.main()
