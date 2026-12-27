"""Unit tests for trim_oura_sleep_phasing.py. Run from the project root: python -m unittest discover tests"""
import contextlib
import csv
import io
import os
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


def write_edf(data_dir: Path, start: datetime, records: int):
    """Write just the fixed EDF header, which is all that is read."""
    folder = data_dir / 'DATALOG' / f'{start:%Y%m%d}'
    folder.mkdir(parents=True, exist_ok=True)
    header = (' ' * 168 + f'{start:%d.%m.%y%H.%M.%S}' + ' ' * 52 + f'{records:<8}' + f'{60:<8}').ljust(256)
    (folder / f'{start:%Y%m%d_%H%M%S}_BRP.edf').write_bytes(header.encode('ascii'))


def staging_row(start: datetime, detailed: list[int]) -> str:
    return zeo_row(start, start + len(detailed) * trim.EPOCH, detailed)


class CpapSessionTest(unittest.TestCase):
    def test_reads_sessions_and_skips_empty_and_corrupt_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir = Path(tmp)
            write_edf(data_dir, at('01:00:30'), 90)
            write_edf(data_dir, at('04:00'), 0)
            write_edf(data_dir, at('05:00'), -1)
            (data_dir / 'DATALOG' / 'bad_BRP.edf').write_bytes(b'0')
            with contextlib.redirect_stderr(io.StringIO()) as err:
                sessions = trim.read_cpap_sessions(data_dir)
            self.assertEqual([(at('01:00:30'), at('02:30:30'))], sessions)
            self.assertIn('bad_BRP.edf', err.getvalue())

    def test_sessions_with_any_gap_stay_separate(self):
        a, b = (at('01:00'), at('02:00')), (at('02:00:01'), at('03:00'))
        self.assertEqual([a, b], trim.merge_overlapping([b, a]))

    def test_merges_overlapping_sessions(self):
        outer, inner = (at('01:00'), at('04:00')), (at('02:00'), at('03:00'))
        self.assertEqual([outer], trim.merge_overlapping([outer, inner, outer]))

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
        write_edf(self.cpap, at('01:00'), 60)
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
        write_edf(self.cpap, at('03:00'), 30)
        self.run_main()
        self.assertEqual([('00:55:00', '02:05:00'), ('02:55:00', '03:35:00')], self.spans())
        self.assertIn('0 files written, 1 up to date', self.run_main())

    def test_short_sessions_are_dropped(self):
        write_edf(self.cpap, at('03:00'), 19)  # too short, even though the margins would make it 29 minutes
        write_edf(self.cpap, at('04:00'), 10)  # too short, although close to the next one
        write_edf(self.cpap, at('04:12'), 20)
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

    def test_refuses_to_overwrite_source(self):
        with self.assertRaises(SystemExit):
            self.run_main(OURA_SLEEP_STAGING_TO_OSCAR_DIR=str(self.source))

    def test_requires_a_cpap_source(self):
        with self.assertRaises(SystemExit):
            self.run_main(AIRBRIDGE_ENABLED='false')

    def test_does_nothing_without_target(self):
        self.assertIn('not trimming', self.run_main(OURA_SLEEP_STAGING_TO_OSCAR_DIR=''))


if __name__ == '__main__':
    unittest.main()
