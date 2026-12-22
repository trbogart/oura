"""Unit tests for export_oura.py. Run from the project root: python -m unittest discover tests

The Oura API is replaced by an in-memory fake, so no network access or credentials are needed.
Set ZEO_REFERENCE_DIR to a folder of known-good Zeo CSV files (e.g. SomnoTrace's SOMNOSTAGE) to also check
the staging output against them; that test is skipped otherwise.
"""
import contextlib
import csv
import glob
import io
import os
import tempfile
import unittest
from datetime import date, datetime, timedelta, timezone

import export_oura
from export_oura import (Exporter, ZEO_HEADER, combine_sessions, count_awakenings, date_chunks, format_date,
                         is_counted_session, is_empty_row, is_overnight_start, night_sessions, oscar_day, parse_date,
                         read_csv_rows, read_zeo_rows, write_csv_rows, write_zeo_rows, zeo_sleep_staging)

PST = '-08:00'


def session(day: str, start: str, minutes: int, type_: str = 'long_sleep', efficiency: float = 0.8,
            phases: str | None = None, **extra) -> dict:
    """An Oura sleep session. start is local time (yyyy-mm-ddThh:mm); phases default to sleep then wake."""
    begin = datetime.fromisoformat(start + PST)
    epochs = minutes * 2
    if phases is None:
        asleep_epochs = int(epochs * efficiency)
        phases = '2' * asleep_epochs + '4' * (epochs - asleep_epochs)
    asleep = sum(1 for p in phases if p != '4') * 30
    s = {
        'day': day, 'type': type_,
        'bedtime_start': begin.isoformat(), 'bedtime_end': (begin + timedelta(minutes=minutes)).isoformat(),
        'time_in_bed': minutes * 60, 'total_sleep_duration': asleep, 'awake_time': minutes * 60 - asleep,
        'deep_sleep_duration': asleep // 4, 'rem_sleep_duration': asleep // 4, 'latency': 600,
        'lowest_heart_rate': 55, 'average_heart_rate': 60.0, 'average_hrv': 40, 'average_breath': 14.0,
        'restless_periods': 10, 'sleep_phase_30_sec': phases,
    }
    s.update(extra)
    return s


def daily(day: str, readiness=80, sleep=75, spo2=97.0, bdi=1, activity=90, temp=0.1) -> dict:
    """Records for the four daily endpoints on one day."""
    return {
        'daily_readiness': {'day': day, 'score': readiness, 'temperature_deviation': temp},
        'daily_sleep': {'day': day, 'score': sleep},
        'daily_spo2': {'day': day, 'spo2_percentage': {'average': spo2}, 'breathing_disturbance_index': bdi},
        'daily_activity': {'day': day, 'score': activity},
    }


class FakeExporter(Exporter):
    """Exporter whose API returns records from memory, filtered by day like the Oura API."""

    def __init__(self, sessions=(), days=()):
        super().__init__('id', 'secret')
        self.data = {'sleep': list(sessions)}
        for d in days:
            for endpoint, record in d.items():
                self.data.setdefault(endpoint, []).append(record)
        self.calls = []
        self.on_call = None

    def _authenticate(self):
        return {'access_token': 'token'}

    def _api_get(self, token, endpoint, params):
        self.calls.append((endpoint, params['start_date'], params['end_date']))
        if self.on_call:
            self.on_call(endpoint, params)
        return {'data': [r for r in self.data.get(endpoint, [])
                         if params['start_date'] <= r['day'] < params['end_date']]}


def full_day(day: str, start: str) -> tuple[dict, dict]:
    """A day with complete data: a night's sleep plus all daily records."""
    return session(day, start, 480), daily(day)


def run_quietly(fn, *args, **kwargs) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        fn(*args, **kwargs)
    return out.getvalue()


def read_rows(path: str) -> list[dict]:
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


class DateTests(unittest.TestCase):
    def test_parse_date_accepts_both_formats(self):
        self.assertEqual(parse_date('12/21/2026'), date(2026, 12, 21))
        self.assertEqual(parse_date('2026-12-21'), date(2026, 12, 21))

    def test_format_date(self):
        self.assertEqual(format_date(date(2026, 1, 5)), '01/05/2026')

    def test_date_chunks_splits_long_ranges(self):
        chunks = list(date_chunks(date(2026, 1, 1), date(2026, 3, 5)))
        self.assertEqual(chunks[0], (date(2026, 1, 1), date(2026, 1, 30)))
        self.assertEqual(chunks[-1][1], date(2026, 3, 5))
        self.assertTrue(all((e - s).days < export_oura.api_max_days for s, e in chunks))
        for (_, end), (start, _) in zip(chunks, chunks[1:]):
            self.assertEqual(start, end + timedelta(days=1))

    def test_date_chunks_never_span_keys(self):
        chunks = list(date_chunks(date(2026, 1, 20), date(2026, 3, 10), key=lambda d: (d.year, d.month)))
        self.assertEqual(chunks, [(date(2026, 1, 20), date(2026, 1, 31)), (date(2026, 2, 1), date(2026, 2, 28)),
                                  (date(2026, 3, 1), date(2026, 3, 10))])

    def test_oscar_day_splits_at_noon(self):
        self.assertEqual(oscar_day(datetime(2026, 12, 21, 11, 59)), date(2026, 12, 20))
        self.assertEqual(oscar_day(datetime(2026, 12, 21, 12, 0)), date(2026, 12, 21))
        self.assertEqual(oscar_day(datetime(2026, 12, 21, 23, 0)), date(2026, 12, 21))


class SessionSelectionTests(unittest.TestCase):
    def test_count_awakenings_ignores_wake_at_start_and_end(self):
        self.assertEqual(count_awakenings('44224212442244'), 2)
        self.assertEqual(count_awakenings('2222'), 0)
        self.assertIsNone(count_awakenings(''))
        self.assertIsNone(count_awakenings(None))

    def test_is_counted_session(self):
        self.assertTrue(is_counted_session(session('2026-12-21', '2026-12-20T22:00', 30)))
        self.assertFalse(is_counted_session(session('2026-12-21', '2026-12-20T22:00', 29)))
        self.assertFalse(is_counted_session(session('2026-12-21', '2026-12-20T22:00', 480, 'deleted')))
        self.assertTrue(is_counted_session({'sleep_phase_30_sec': '2' * 60}))  # length from phases

    def test_is_overnight_start(self):
        def starts(at):
            return is_overnight_start(session('2026-12-21', at, 120))
        self.assertTrue(starts('2026-12-20T18:00'))
        self.assertTrue(starts('2026-12-21T05:59'))
        self.assertFalse(starts('2026-12-20T17:59'))
        self.assertFalse(starts('2026-12-21T06:00'))

    @staticmethod
    def names(sessions):
        return [s['name'] for s in night_sessions(sessions)]

    def test_main_session_is_long_sleep_not_longest(self):
        day = [session('2026-12-21', '2026-12-20T13:00', 300, 'sleep', name='nap'),
               session('2026-12-21', '2026-12-20T22:00', 240, name='main')]
        self.assertEqual(self.names(day), ['main'])

    def test_naps_and_dozes_are_excluded(self):
        day = [session('2026-12-21', '2026-12-20T19:00', 60, 'rest', efficiency=0.9, name='doze'),
               session('2026-12-21', '2026-12-20T21:00', 540, name='main'),
               session('2026-12-21', '2026-12-21T14:00', 60, 'sleep', name='nap')]
        self.assertEqual(self.names(day), ['main'])

    def test_split_night_after_main(self):
        day = [session('2026-12-21', '2026-12-20T22:00', 240, name='main'),
               session('2026-12-21', '2026-12-21T03:30', 150, 'sleep', name='after'),  # 1.5 h gap
               session('2026-12-21', '2026-12-21T08:30', 60, 'sleep', name='nap')]  # 2.5 h gap
        self.assertEqual(self.names(day), ['main', 'after'])

    def test_split_night_before_main(self):
        day = [session('2026-12-21', '2026-12-20T22:00', 120, 'sleep', efficiency=0.85, name='first'),
               session('2026-12-21', '2026-12-21T01:00', 300, name='main')]
        self.assertEqual(self.names(day), ['first', 'main'])

    def test_earlier_session_must_be_mostly_asleep_and_not_a_nap_type(self):
        restless = [session('2026-12-21', '2026-12-20T22:00', 120, 'sleep', efficiency=0.45, name='first'),
                    session('2026-12-21', '2026-12-21T01:00', 300, name='main')]
        nap_type = [session('2026-12-21', '2026-12-20T22:00', 120, 'late_nap', efficiency=0.9, name='first'),
                    session('2026-12-21', '2026-12-21T01:00', 300, name='main')]
        self.assertEqual(self.names(restless), ['main'])
        self.assertEqual(self.names(nap_type), ['main'])

    def test_gap_longer_than_window_is_excluded(self):
        day = [session('2026-12-21', '2026-12-20T19:00', 60, 'sleep', efficiency=0.9, name='early'),
               session('2026-12-21', '2026-12-20T22:30', 450, name='main')]  # 2.5 h gap
        self.assertEqual(self.names(day), ['main'])

    def test_three_part_night(self):
        day = [session('2026-12-21', '2026-12-20T21:00', 90, 'sleep', efficiency=0.9, name='a'),
               session('2026-12-21', '2026-12-20T23:30', 210, name='main'),
               session('2026-12-21', '2026-12-21T04:00', 150, 'sleep', name='c')]
        self.assertEqual(self.names(day), ['a', 'main', 'c'])

    def test_fallback_main_without_long_sleep(self):
        short_night = [session('2026-09-10', '2026-09-09T22:01', 185, 'sleep', name='night'),
                       session('2026-09-10', '2026-09-10T05:38', 182, 'sleep', name='late')]
        late_nap_night = [session('2022-01-13', '2022-01-12T21:25', 614, 'late_nap', name='night')]
        self.assertEqual(self.names(short_night), ['night'])
        self.assertEqual(self.names(late_nap_night), ['night'])

    def test_no_overnight_sleep(self):
        daytime = [session('2023-02-18', '2023-02-18T11:24', 182, 'sleep', name='nap')]
        too_short = [session('2022-10-15', '2022-10-14T21:06', 54, 'sleep', name='doze')]
        self.assertEqual(night_sessions(daytime), [])
        self.assertEqual(night_sessions(too_short), [])
        self.assertEqual(night_sessions([]), [])


class CombineSessionsTests(unittest.TestCase):
    def test_single_session_is_unchanged(self):
        s = session('2026-12-21', '2026-12-20T22:00', 480, average_heart_rate=58.125, average_breath=14.875)
        combined = combine_sessions([s])
        for key in ('time_in_bed', 'total_sleep_duration', 'lowest_heart_rate', 'average_heart_rate',
                    'average_hrv', 'average_breath', 'latency', 'restless_periods'):
            self.assertEqual(combined[key], s[key], key)

    def test_split_night_is_merged(self):
        a = session('2026-12-21', '2026-12-20T22:00', 240, efficiency=0.875, lowest_heart_rate=52,
                    average_heart_rate=58.0, average_hrv=40, average_breath=14.0, latency=900, restless_periods=10)
        b = session('2026-12-21', '2026-12-21T04:00', 120, efficiency=0.875, lowest_heart_rate=55,
                    average_heart_rate=61.0, average_hrv=None, average_breath=15.0, latency=300, restless_periods=4)
        c = combine_sessions([a, b])
        self.assertEqual(c['time_in_bed'], 360 * 60)  # the gap is not time in bed
        self.assertEqual(c['total_sleep_duration'], a['total_sleep_duration'] + b['total_sleep_duration'])
        self.assertEqual(c['restless_periods'], 14)
        self.assertEqual(c['lowest_heart_rate'], 52)
        self.assertEqual(c['average_heart_rate'], 59.0)  # weighted by sleep time: (58 * 2 + 61) / 3
        self.assertEqual(c['average_breath'], 14.333)
        self.assertEqual(c['average_hrv'], 40)  # missing values are skipped
        self.assertEqual(c['latency'], 900)  # from the longest session

    def test_hrv_is_a_whole_number(self):
        a = session('2026-12-21', '2026-12-20T22:00', 240, average_hrv=40)
        b = session('2026-12-21', '2026-12-21T03:00', 120, average_hrv=45)
        self.assertIsInstance(combine_sessions([a, b])['average_hrv'], int)

    def test_gaps_count_as_awakenings(self):
        phases = '2242' * 30  # 30 awakenings inside the session, none at the ends
        a = session('2026-12-21', '2026-12-20T22:00', 60, phases=phases)
        within = count_awakenings(phases)
        self.assertEqual(combine_sessions([a])['awakenings'], within)
        self.assertEqual(combine_sessions([a, a])['awakenings'], 2 * within + 1)
        self.assertEqual(combine_sessions([a, a, a])['awakenings'], 3 * within + 2)

    def test_no_sessions(self):
        self.assertEqual(combine_sessions([]), {})


class ZeoTests(unittest.TestCase):
    # Oura: 1=deep, 2=light, 3=REM, 4=awake. Zeo: 1=wake, 2=REM, 3=light, 4=deep
    OURA = '4444' '222222' '111111' '44' '333333' '2222' '44'
    ZEO = '1 1 1 1 3 3 3 3 3 3 4 4 4 4 4 4 1 1 2 2 2 2 2 2 3 3 3 3 1 1'

    def test_hand_worked_example(self):
        # 30 epochs (15 min): wake 8 (4 min), REM 6 (3 min), light 10 (5 min), deep 6 (3 min).
        # Time to Z: 4 wake epochs = 2 min. Awakenings: 2 wake runs after the start (the last one counts).
        # 5-minute blocks: 1111333333 -> 3; 4444441122 -> 4; 2222333311 -> tie of 2 and 3 -> lowest code, 2.
        # ZQ: (5 + 1.5 * 3 + 2.5 * 3 - 0.5 * 4) / 60 * 8.5 - 2 / 15 * 8.5 = 2.125 - 1.133 = 0.99 -> 1
        start, row = zeo_sleep_staging({'sleep_phase_30_sec': self.OURA,
                                        'bedtime_start': '2026-12-20T22:00:00.000-08:00',
                                        'bedtime_end': '2026-12-20T22:15:00.000-08:00'})
        self.assertEqual(start, datetime(2026, 12, 20, 22, 0))
        self.assertEqual(row, '2026-12-20 22:00:00,2026-12-20 22:15:00,2026-12-20 22:15:00,1,2,4,3,5,3,2,0,'
                              f'"{self.ZEO}","3 4 2"')

    def test_minutes_round_half_up(self):
        _, row = zeo_sleep_staging({'sleep_phase_30_sec': '2224442', 'bedtime_start': '2026-12-20T22:00:00'})
        fields = row.split(',')
        self.assertEqual(fields[5], '2')  # 3 wake epochs = 1.5 min -> 2
        self.assertEqual(fields[7], '2')  # 4 light epochs = 2 min

    def test_all_wake(self):
        _, row = zeo_sleep_staging({'sleep_phase_30_sec': '4' * 74, 'bedtime_start': '2026-10-08T23:13:54'})
        fields = row.split(',')
        self.assertEqual(fields[3], '0')  # ZQ is never negative
        self.assertEqual(fields[4], '0')  # Time to Z is 0 when there is no sleep
        self.assertEqual(fields[5], '37')

    def test_end_time_crosses_dst_change(self):
        # Nov 1 2026: clocks go back at 2 AM. 7 h after 22:23:35 PDT is 04:23:35 PST.
        _, row = zeo_sleep_staging({'sleep_phase_30_sec': '2' * 840,
                                    'bedtime_start': '2026-10-31T22:23:35-07:00',
                                    'bedtime_end': '2026-11-01T04:23:35-08:00'})
        self.assertTrue(row.startswith('2026-10-31 22:23:35,2026-11-01 04:23:35,'))

    def test_no_staging_data(self):
        self.assertIsNone(zeo_sleep_staging({'bedtime_start': '2026-12-20T22:00:00'}))
        self.assertIsNone(zeo_sleep_staging({'sleep_phase_30_sec': '2222'}))

    def test_zeo_rows_round_trip_sorted(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'day.csv')
            rows = {'2026-12-20 23:00:00': '2026-12-20 23:00:00,x', '2026-12-20 21:00:00': '2026-12-20 21:00:00,y'}
            write_zeo_rows(path, rows)
            with open(path, newline='') as f:
                self.assertEqual(f.read(), ZEO_HEADER + '\n2026-12-20 21:00:00,y\n2026-12-20 23:00:00,x\n')
            self.assertEqual(read_zeo_rows(path), rows)

    @unittest.skipUnless(os.environ.get('ZEO_REFERENCE_DIR'), 'set ZEO_REFERENCE_DIR to check reference files')
    def test_matches_reference_files(self):
        """Convert each reference file's stages back to Oura codes; the output must match byte for byte."""
        to_oura = {'4': '1', '3': '2', '2': '3', '1': '4'}
        files = glob.glob(os.path.join(os.environ['ZEO_REFERENCE_DIR'], '**', '*.csv'), recursive=True)
        self.assertTrue(files)
        for path in files:
            with self.subTest(path=path), open(path, newline='') as f:
                content = f.read()
                ref = next(csv.DictReader(io.StringIO(content)))
                phases = ''.join(to_oura[c] for c in ref['Detailed Sleep Graph'].split())
                duration = timedelta(seconds=30 * len(phases))
                start_wall = datetime.fromisoformat(ref['Start of Night'])
                # Any difference between wall-clock and actual duration is a clock change (DST) overnight
                shift = datetime.fromisoformat(ref['End of Night']) - start_wall - duration
                start = start_wall.replace(tzinfo=timezone.utc)
                end = (start + duration).astimezone(timezone(shift))
                _, row = zeo_sleep_staging({'sleep_phase_30_sec': phases, 'bedtime_start': start.isoformat(),
                                            'bedtime_end': end.isoformat()})
                self.assertEqual(ZEO_HEADER + '\n' + row + '\n', content)


class CsvFileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.tmp.name, 'sub', 'out.csv')

    def tearDown(self):
        self.tmp.cleanup()

    @staticmethod
    def row(day: str, **values) -> dict:
        return {export_oura.DATE: day, **values}

    def test_is_empty_row(self):
        self.assertTrue(is_empty_row({export_oura.DATE: '01/01/2026', export_oura.SLEEP_SCORE: None, export_oura.HRV: ''}))
        self.assertFalse(is_empty_row({export_oura.DATE: '01/01/2026', export_oura.HRV: 0}))

    def test_trims_empty_rows_at_the_ends_and_fills_gaps(self):
        rows = [self.row('01/01/2026'), self.row('01/02/2026', **{export_oura.SLEEP_SCORE: 80}),
                self.row('01/03/2026'), self.row('01/05/2026', **{export_oura.SLEEP_SCORE: 70}), self.row('01/06/2026')]
        self.assertEqual(write_csv_rows(self.path, rows), (date(2026, 1, 2), date(2026, 1, 5)))
        written = read_rows(self.path)
        self.assertEqual([r[export_oura.DATE] for r in written], ['01/02/2026', '01/03/2026', '01/04/2026', '01/05/2026'])
        self.assertEqual([r[export_oura.SLEEP_SCORE] for r in written], ['80', '', '', '70'])
        self.assertEqual(list(written[0]), export_oura.FIELDNAMES)

    def test_file_without_data_is_not_written(self):
        self.assertIsNone(write_csv_rows(self.path, [self.row('01/01/2026'), self.row('01/02/2026')]))
        self.assertFalse(os.path.exists(self.path))

    def test_merges_with_existing_rows(self):
        write_csv_rows(self.path, [self.row('01/01/2026', **{export_oura.SLEEP_SCORE: 80}),
                                   self.row('01/02/2026', **{export_oura.SLEEP_SCORE: 81})])
        write_csv_rows(self.path, [self.row('01/02/2026', **{export_oura.SLEEP_SCORE: 90}),
                                   self.row('01/04/2026', **{export_oura.SLEEP_SCORE: 70})])
        self.assertEqual({d: r[export_oura.SLEEP_SCORE] for d, r in read_csv_rows(self.path).items()},
                         {date(2026, 1, 1): '80', date(2026, 1, 2): '90', date(2026, 1, 3): '',
                          date(2026, 1, 4): '70'})

    def test_unchanged_file_is_not_rewritten(self):
        rows = [self.row('01/01/2026', **{export_oura.SLEEP_SCORE: 80})]
        self.assertIsNotNone(write_csv_rows(self.path, rows))
        mtime = os.path.getmtime(self.path)
        os.utime(self.path, (mtime - 100, mtime - 100))
        self.assertIsNone(write_csv_rows(self.path, rows))
        self.assertEqual(os.path.getmtime(self.path), mtime - 100)

    def test_reads_iso_dates(self):
        os.makedirs(os.path.dirname(self.path))
        with open(self.path, 'w', newline='') as f:
            f.write('Date,Sleep Score\n2026-01-01,80\n')
        self.assertEqual(list(read_csv_rows(self.path)), [date(2026, 1, 1)])
        self.assertEqual(read_csv_rows(os.path.join(self.tmp.name, 'missing.csv')), {})


class FetchDataTests(unittest.TestCase):
    def test_row_values(self):
        sessions = [session('2026-12-21', '2026-12-20T22:00', 240, efficiency=0.75, lowest_heart_rate=52),
                    session('2026-12-21', '2026-12-21T03:00', 120, 'sleep', efficiency=0.75),
                    session('2026-12-21', '2026-12-21T14:00', 60, 'sleep', efficiency=0.5)]  # nap: excluded
        exporter = FakeExporter(sessions, [daily('2026-12-21', spo2=0.0, activity=0)])
        [row] = exporter._fetch_data({}, date(2026, 12, 21), date(2026, 12, 21))
        self.assertEqual(row[export_oura.DATE], '12/21/2026')
        self.assertEqual(row[export_oura.TIME_IN_BED], 360)
        self.assertEqual(row[export_oura.SLEEP_TIME], 270)
        self.assertEqual(row[export_oura.AWAKE], 90)
        self.assertEqual(row[export_oura.SLEEP_EFFICIENCY], 75.0)
        self.assertEqual(row[export_oura.RESTLESS], round(20 / 6, 2))
        self.assertEqual(row[export_oura.AWAKENINGS], round(1 / 6, 2))  # the gap between the sessions
        self.assertEqual(row[export_oura.RHR], 52)
        self.assertIsNone(row[export_oura.SPO2])  # Oura reports 0 for no data
        self.assertIsNone(row[export_oura.ACTIVITY_SCORE])
        self.assertEqual(row[export_oura.READINESS_SCORE], 80)

    def test_day_without_overnight_sleep(self):
        exporter = FakeExporter([session('2026-12-21', '2026-12-21T13:00', 90, 'sleep')], [daily('2026-12-21')])
        [row] = exporter._fetch_data({}, date(2026, 12, 21), date(2026, 12, 21))
        self.assertIsNone(row[export_oura.TIME_IN_BED])
        self.assertIsNone(row[export_oura.SLEEP_EFFICIENCY])
        self.assertEqual(row[export_oura.SLEEP_SCORE], 75)

    def test_one_row_per_day_even_without_data(self):
        rows = FakeExporter()._fetch_data({}, date(2026, 12, 1), date(2026, 12, 3))
        self.assertEqual([r[export_oura.DATE] for r in rows], ['12/01/2026', '12/02/2026', '12/03/2026'])
        self.assertTrue(all(is_empty_row(r) for r in rows))


class CsvExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name
        sessions, days = [], []
        for day, start in [('2026-01-30', '2026-01-29T22:00'), ('2026-01-31', '2026-01-30T22:00'),
                           ('2026-02-01', '2026-01-31T22:00'), ('2026-02-02', '2026-02-01T22:00'),
                           ('2026-04-01', '2026-03-31T22:00')]:
            s, d = full_day(day, start)
            sessions.append(s)
            days.append(d)
        self.exporter = FakeExporter(sessions, days)

    def tearDown(self):
        self.tmp.cleanup()

    def month_file(self, month: str) -> str:
        return os.path.join(self.dir, 'oura_data', month[:4], f'oura_{month}.csv')

    def test_monthly_files(self):
        out = run_quietly(self.exporter.run, output_dir=os.path.join(self.dir, 'oura_data'),
                          start_date=date(2026, 1, 1), end_date=date(2026, 4, 30))
        self.assertEqual([r[export_oura.DATE] for r in read_rows(self.month_file('202601'))], ['01/30/2026', '01/31/2026'])
        self.assertEqual([r[export_oura.DATE] for r in read_rows(self.month_file('202602'))], ['02/01/2026', '02/02/2026'])
        self.assertFalse(os.path.exists(self.month_file('202603')))  # no data that month
        self.assertEqual([r[export_oura.DATE] for r in read_rows(self.month_file('202604'))], ['04/01/2026'])
        self.assertEqual(out.splitlines(), [f'Exported 2 total rows to {self.month_file("202601")}',
                                            f'Exported 2 total rows to {self.month_file("202602")}',
                                            f'Exported 1 total rows to {self.month_file("202604")}'])

    def test_single_file(self):
        path = os.path.join(self.dir, 'all.csv')
        out = run_quietly(self.exporter.run, export_file=path, start_date=date(2026, 1, 1),
                          end_date=date(2026, 4, 30))
        rows = read_rows(path)
        self.assertEqual((rows[0][export_oura.DATE], rows[-1][export_oura.DATE]), ('01/30/2026', '04/01/2026'))
        self.assertEqual(len(rows), 62)  # empty rows fill the gap between Feb 2 and Apr 1
        self.assertEqual(out.splitlines(), [f'Exported 62 total rows to {path}'])
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'oura_data')))

    def test_no_data_writes_nothing(self):
        out = run_quietly(FakeExporter().run, output_dir=os.path.join(self.dir, 'oura_data'),
                          start_date=date(2026, 1, 1), end_date=date(2026, 2, 28))
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'oura_data')))
        self.assertEqual(out.strip(), 'No new CSV data to export.')

    def test_each_file_is_written_before_the_next_is_fetched(self):
        def check(endpoint, params):
            if endpoint == 'daily_readiness' and params['start_date'] == '2026-02-01':
                self.assertTrue(os.path.exists(self.month_file('202601')))
                check.seen = True
        check.seen = False
        self.exporter.on_call = check
        run_quietly(self.exporter.run, output_dir=os.path.join(self.dir, 'oura_data'),
                    start_date=date(2026, 1, 1), end_date=date(2026, 2, 28))
        self.assertTrue(check.seen)

    def test_incremental_run_refetches_only_the_last_complete_day(self):
        out_dir = os.path.join(self.dir, 'oura_data')
        run_quietly(self.exporter.run, output_dir=out_dir, start_date=date(2026, 1, 1), end_date=date(2026, 2, 2))
        self.exporter.calls.clear()
        out = run_quietly(self.exporter.run, output_dir=out_dir, num_days=30, end_date=date(2026, 2, 2))
        self.assertEqual({c[1] for c in self.exporter.calls}, {'2026-02-02'})
        self.assertEqual(out.strip(), 'No new CSV data to export.')

    def test_force_refetches_the_whole_window(self):
        out_dir = os.path.join(self.dir, 'oura_data')
        run_quietly(self.exporter.run, output_dir=out_dir, start_date=date(2026, 1, 1), end_date=date(2026, 2, 2))
        self.exporter.calls.clear()
        run_quietly(self.exporter.run, output_dir=out_dir, num_days=10, end_date=date(2026, 2, 2), force=True)
        self.assertEqual(min(c[1] for c in self.exporter.calls), '2026-01-24')


class StagingExportTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def stage(self, sessions, start: date, end: date, force=False) -> str:
        return run_quietly(FakeExporter(sessions)._export_sleep_staging, {}, self.dir, start, end, force)

    def starts(self, day: str) -> list[str]:
        return list(read_zeo_rows(os.path.join(self.dir, f'{day}.csv')))

    def test_one_file_per_oscar_day(self):
        self.stage([session('2026-12-20', '2026-12-19T21:00', 480),
                    session('2026-12-21', '2026-12-21T00:30', 360),  # after midnight: still the 20th's night
                    session('2026-12-21', '2026-12-21T14:00', 60, 'sleep')],  # nap: excluded
                   date(2026, 12, 20), date(2026, 12, 21))
        self.assertEqual(sorted(os.listdir(self.dir)), ['20261219.csv', '20261220.csv'])
        self.assertEqual(self.starts('20261219'), ['2026-12-19 21:00:00'])
        self.assertEqual(self.starts('20261220'), ['2026-12-21 00:30:00'])

    def test_split_night_has_one_row_per_session(self):
        self.stage([session('2026-12-21', '2026-12-20T22:00', 240),
                    session('2026-12-21', '2026-12-21T03:00', 120, 'sleep')], date(2026, 12, 21), date(2026, 12, 21))
        self.assertEqual(self.starts('20261220'), ['2026-12-20 22:00:00', '2026-12-21 03:00:00'])

    def test_older_files_are_skipped_and_the_latest_gains_new_sessions(self):
        write_zeo_rows(os.path.join(self.dir, '20261219.csv'), {'2026-12-19 21:00:00': '2026-12-19 21:00:00,old'})
        write_zeo_rows(os.path.join(self.dir, '20261220.csv'), {'2026-12-20 22:00:00': '2026-12-20 22:00:00,old'})
        out = self.stage([session('2026-12-20', '2026-12-19T21:00', 480),
                          session('2026-12-21', '2026-12-20T22:00', 240),
                          session('2026-12-21', '2026-12-21T03:00', 120, 'sleep')],
                         date(2026, 12, 20), date(2026, 12, 21))
        self.assertEqual(read_zeo_rows(os.path.join(self.dir, '20261219.csv')),
                         {'2026-12-19 21:00:00': '2026-12-19 21:00:00,old'})
        latest = read_zeo_rows(os.path.join(self.dir, '20261220.csv'))
        self.assertEqual(latest['2026-12-20 22:00:00'], '2026-12-20 22:00:00,old')  # existing rows are kept
        self.assertIn('2026-12-21 03:00:00', latest)
        self.assertIn('Exported 1 sleep staging sessions', out)

    def test_nothing_new(self):
        sessions = [session('2026-12-21', '2026-12-20T22:00', 480)]
        self.stage(sessions, date(2026, 12, 21), date(2026, 12, 21))
        self.assertIn('No new sleep staging data to export.', self.stage(sessions, date(2026, 12, 21),
                                                                         date(2026, 12, 21)))

    def test_force_rebuilds_files_from_scratch(self):
        write_zeo_rows(os.path.join(self.dir, '20261218.csv'), {'2026-12-18 14:00:00': '2026-12-18 14:00:00,nap'})
        write_zeo_rows(os.path.join(self.dir, '20261219.csv'), {'2026-12-19 15:00:00': '2026-12-19 15:00:00,nap'})
        write_zeo_rows(os.path.join(self.dir, '20261210.csv'), {'2026-12-10 22:00:00': '2026-12-10 22:00:00,x'})
        out = self.stage([session('2026-12-19', '2026-12-19T13:00', 90, 'sleep'),  # nap-only day
                          session('2026-12-20', '2026-12-19T21:00', 480)],
                         date(2026, 12, 19), date(2026, 12, 20), force=True)
        self.assertFalse(os.path.exists(os.path.join(self.dir, '20261218.csv')))  # no overnight sleep
        self.assertEqual(self.starts('20261219'), ['2026-12-19 21:00:00'])  # stale nap row dropped
        self.assertEqual(self.starts('20261210'), ['2026-12-10 22:00:00'])  # outside the range: untouched
        self.assertIn('Removed', out)


if __name__ == '__main__':
    unittest.main()
