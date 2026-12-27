import csv
import io
import json
import math
import os
import re
import secrets
import webbrowser
from argparse import ArgumentParser
from datetime import date, datetime, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
from numbers import Number
from urllib.parse import urlencode, urlparse, parse_qs

import requests
from dotenv import load_dotenv

AUTH_URL = 'https://cloud.ouraring.com/oauth/authorize'
TOKEN_URL = 'https://api.ouraring.com/oauth/token'
API_BASE = 'https://api.ouraring.com/v2/usercollection'
REDIRECT_URI = 'http://localhost:8080/callback'
TOKEN_FILE = '.oura_token.json'

api_max_days = 30
default_output_dir = 'oura_data'
default_num_days = 30
min_sleep_session_minutes = 30  # shorter sleep sessions are ignored (CSV and sleep staging)
split_night_gap_minutes = 120  # sessions this close to the main sleep (before or after) are part of the same night
split_night_min_efficiency = 60  # an earlier session must be at least this % asleep (to exclude dozes before bed)
nap_types = ('rest', 'late_nap')  # Oura session types never included before the main sleep
fallback_main_minutes = 120  # without a long_sleep, the main sleep must be at least this long and start overnight
night_start_hour, night_end_hour = 18, 6  # overnight: 6 PM the evening before to 6 AM on the Oura day

DATE = 'Date'
READINESS_SCORE = 'Readiness Score'
SLEEP_SCORE = 'Sleep Score'
RHR = 'Lowest Resting HR'
AVG_RHR = 'Average Resting HR'
HRV = 'Average HRV'
SPO2 = 'SpO2 (%)'
BDI = 'Breathing Disturbance Index'
RESTLESS = 'Restless Periods / hr'
AWAKENINGS = 'Awakenings / hr'
RESP_RATE = 'Respiratory Rate'
ACTIVITY_SCORE = 'Activity Score'
TIME_IN_BED = 'Time in Bed (min)'
SLEEP_TIME = 'Sleep Time (min)'
DEEP_SLEEP = 'Deep Sleep (min)'
REM_SLEEP = 'REM Sleep (min)'
LATENCY = 'Latency (min)'
AWAKE = 'Awake Time (min)'
SLEEP_EFFICIENCY = 'Sleep Efficiency (%)'
TEMP = 'Temperature Deviation'

FIELDNAMES = [
    DATE, READINESS_SCORE, SLEEP_SCORE, RHR, HRV, SPO2, SLEEP_EFFICIENCY, BDI, RESTLESS, AWAKENINGS,
    AVG_RHR, RESP_RATE, ACTIVITY_SCORE, TIME_IN_BED, SLEEP_TIME, LATENCY, AWAKE, DEEP_SLEEP, REM_SLEEP, TEMP
]


def parse_date(value: str) -> date:
    """Parse a date in either yyyy-mm-dd or mm/dd/yyyy format."""
    try:
        return datetime.strptime(value, '%m/%d/%Y').date()
    except ValueError:
        return date.fromisoformat(value)


def format_date(d: date) -> str:
    return d.strftime('%m/%d/%Y')


def count_awakenings(phases: str | None) -> int | None:
    """Count runs of awake ('4') epochs, excluding runs at the start or end of the session."""
    if not phases:
        return None
    return sum(1 for m in re.finditer('4+', phases) if m.start() > 0 and m.end() < len(phases))


def is_counted_session(session: dict) -> bool:
    """Whether a sleep session is long enough (and not deleted) to be included in the export."""
    if session.get('type') == 'deleted':
        return False
    seconds = session.get('time_in_bed') or len(session.get('sleep_phase_30_sec') or '') * 30
    return seconds >= min_sleep_session_minutes * 60


def is_overnight_start(session: dict) -> bool:
    """Whether a session starts between night_start_hour the evening before its Oura day and night_end_hour."""
    if not session.get('day') or not session.get('bedtime_start'):
        return False
    start = datetime.fromisoformat(session['bedtime_start']).replace(tzinfo=None)
    day = datetime.fromisoformat(session['day'])
    return day - timedelta(hours=24 - night_start_hour) <= start < day + timedelta(hours=night_end_hour)


def night_sessions(sessions: list[dict]) -> list[dict]:
    """Select a day's overnight sleep: the main session (the longest long_sleep), plus sessions
    within split_night_gap_minutes of it, to cover a night split by a long awakening.

    Without a long_sleep, the longest session of at least fallback_main_minutes starting overnight (night_start_hour
    the evening before to night_end_hour on the day) is used, as Oura sometimes types a short night as sleep or late_nap.
    Otherwise the day has no overnight sleep, so naps don't stand in for a missing night.
    Later sessions are always included. Earlier sessions must also be mostly sleep (split_night_min_efficiency)
    and not an Oura nap type, which excludes dozes before bed. Other naps are excluded by the gap.
    """
    candidates = sorted((s for s in sessions if is_counted_session(s) and s.get('bedtime_start')),
                        key=lambda s: s['bedtime_start'])
    main_candidates = [s for s in candidates if s.get('type') == 'long_sleep']
    if not main_candidates:
        main_candidates = [s for s in candidates if is_overnight_start(s)
                           and (s.get('time_in_bed') or 0) >= fallback_main_minutes * 60]
    if not main_candidates:
        return []
    main = max(main_candidates, key=lambda s: s.get('total_sleep_duration') or 0)
    gap = timedelta(minutes=split_night_gap_minutes)
    i = candidates.index(main)

    night = [main]
    night_end = datetime.fromisoformat(main['bedtime_end'])
    for s in candidates[i + 1:]:
        if datetime.fromisoformat(s['bedtime_start']) - night_end > gap:
            break
        night.append(s)
        night_end = max(night_end, datetime.fromisoformat(s['bedtime_end']))

    night_start = datetime.fromisoformat(main['bedtime_start'])
    for s in reversed(candidates[:i]):
        if night_start - datetime.fromisoformat(s['bedtime_end']) > gap:
            break
        efficiency = 100 * (s.get('total_sleep_duration') or 0) / s['time_in_bed'] if s.get('time_in_bed') else 0
        if s.get('type') in nap_types or efficiency < split_night_min_efficiency:
            break
        night.insert(0, s)
        night_start = datetime.fromisoformat(s['bedtime_start'])
    return night


def combine_sessions(sessions: list[dict]) -> dict:
    """Merge a day's sleep sessions into one, in the shape of an Oura sleep session.

    Durations and counts are summed (gaps between sessions are not included), the lowest heart rate is the minimum,
    averages are weighted by sleep time, and latency comes from the longest session.
    Adds 'awakenings': awakenings within each session, plus one for each gap between sessions.
    """
    if not sessions:
        return {}

    def total(key, values=None):
        values = [v for v in (values if values is not None else (s.get(key) for s in sessions)) if v is not None]
        return sum(values) if values else None

    def weighted_average(key, digits=3):
        pairs = [(s[key], s.get('total_sleep_duration') or 0) for s in sessions if s.get(key) is not None]
        if len(pairs) == 1:
            return pairs[0][0]
        weight = sum(w for _, w in pairs)
        return round(sum(v * w for v, w in pairs) / weight, digits) if weight else None

    lowest = [s['lowest_heart_rate'] for s in sessions if s.get('lowest_heart_rate') is not None]
    longest = max(sessions, key=lambda s: (s.get('total_sleep_duration') or 0, s.get('time_in_bed') or 0))
    combined = {
        'lowest_heart_rate': min(lowest) if lowest else None,
        'average_heart_rate': weighted_average('average_heart_rate'),
        'average_hrv': weighted_average('average_hrv', None),  # Oura reports whole numbers
        'average_breath': weighted_average('average_breath'),
        'latency': longest.get('latency'),
        # Awakenings within each session, plus one for each gap between sessions
        'awakenings': total(None, [count_awakenings(s.get('sleep_phase_30_sec')) for s in sessions]
                            + ([len(sessions) - 1] if len(sessions) > 1 else [])),
    }
    for key in ('time_in_bed', 'total_sleep_duration', 'awake_time', 'deep_sleep_duration', 'rem_sleep_duration',
                'restless_periods'):
        combined[key] = total(key)
    return combined


# Oura sleep_phase_30_sec codes (1=deep, 2=light, 3=REM, 4=awake) to Zeo codes (1=wake, 2=REM, 3=light, 4=deep)
OURA_TO_ZEO = {'1': 4, '2': 3, '3': 2, '4': 1}
ZEO_WAKE, ZEO_REM, ZEO_LIGHT, ZEO_DEEP = 1, 2, 3, 4
ZEO_HEADER = ('Start of Night,End of Night,Rise Time,ZQ,Time to Z,Time in Wake,Time in REM,Time in Light,'
              'Time in Deep,Awakenings,Morning Feel,Detailed Sleep Graph,Sleep Graph')


def _half_minutes(epochs: int) -> int:
    """Convert a count of 30-second epochs to minutes, rounding half up."""
    return (epochs + 1) // 2


def zeo_sleep_staging(session: dict) -> tuple[datetime, str] | None:
    """Build a Zeo-format CSV row (as imported by OSCAR) from an Oura sleep session.

    Returns the local start time of the session and the row (without header or line ending),
    or None if the session has no staging data.
    """
    phases = session.get('sleep_phase_30_sec')
    bedtime_start = session.get('bedtime_start')
    if not phases or not bedtime_start:
        return None

    detailed = [OURA_TO_ZEO.get(p, 0) for p in phases]
    start = datetime.fromisoformat(bedtime_start).replace(microsecond=0)
    end = start + timedelta(seconds=30 * len(detailed))
    # Times are local wall-clock; take the end offset from bedtime_end in case of a DST change overnight
    if session.get('bedtime_end') and start.tzinfo:
        end = end.astimezone(datetime.fromisoformat(session['bedtime_end']).tzinfo)
    start, end = start.replace(tzinfo=None), end.replace(tzinfo=None)
    return start, zeo_row(start, end, detailed)


def zeo_row(start: datetime, end: datetime, detailed: list[int]) -> str:
    """Build a Zeo-format CSV row (without line ending) from local times and 30-second Zeo stage codes."""
    # 5-minute graph: most common stage in each 10-epoch block, ties going to the lowest code
    graph = []
    for i in range(0, len(detailed), 10):
        block = detailed[i:i + 10]
        graph.append(min(set(block), key=lambda stage: (-block.count(stage), stage)))

    wake, rem, light, deep = (_half_minutes(detailed.count(stage))
                              for stage in (ZEO_WAKE, ZEO_REM, ZEO_LIGHT, ZEO_DEEP))
    first_sleep = next((i for i, stage in enumerate(detailed) if stage not in (0, ZEO_WAKE)), None)
    time_to_z = _half_minutes(first_sleep) if first_sleep is not None else 0
    awakenings = sum(1 for i, stage in enumerate(detailed)
                     if i > 0 and stage == ZEO_WAKE and detailed[i - 1] != ZEO_WAKE)
    zq = (light + 1.5 * rem + 2.5 * deep - 0.5 * wake) / 60 * 8.5 - awakenings / 15 * 8.5
    zq = max(0, math.floor(zq + 0.5))

    fmt = '%Y-%m-%d %H:%M:%S'
    fields = [start.strftime(fmt), end.strftime(fmt), end.strftime(fmt), zq, time_to_z, wake, rem, light, deep,
              awakenings, 0, '"' + ' '.join(map(str, detailed)) + '"', '"' + ' '.join(map(str, graph)) + '"']
    return ','.join(map(str, fields))


def oscar_day(start: datetime) -> date:
    """OSCAR (like ResMed) groups sessions into noon-to-noon days, named by the date at the start."""
    return (start - timedelta(hours=12)).date()


def read_zeo_rows(path: str) -> dict[str, str]:
    """Read the rows of a Zeo-format CSV, keyed by their Start of Night."""
    with open(path, 'r', newline='') as f:
        lines = f.read().splitlines()[1:]
    return {line.split(',', 1)[0]: line for line in lines if line}


def write_zeo_rows(path: str, rows: dict[str, str]):
    with open(path, 'w', newline='') as f:
        f.write(ZEO_HEADER + '\n')
        for key in sorted(rows):
            f.write(rows[key] + '\n')


def date_chunks(start_date: date, end_date: date, key=None):
    """Split an inclusive date range into chunks the API accepts.

    If key is given (e.g. the output file for a date), a chunk never spans dates with different keys.
    """
    while start_date <= end_date:
        chunk_end = min(end_date, start_date + timedelta(days=api_max_days - 1))
        if key is not None:
            day = start_date
            while day < chunk_end and key(day + timedelta(days=1)) == key(start_date):
                day += timedelta(days=1)
            chunk_end = day
        yield start_date, chunk_end
        start_date = chunk_end + timedelta(days=1)


def is_empty_row(row: dict) -> bool:
    return all(v in (None, '') for k, v in row.items() if k != DATE)


def read_csv_rows(path: str) -> dict[date, dict]:
    """Read an export file's rows keyed by date (empty if the file doesn't exist)."""
    if not os.path.exists(path):
        return {}
    with open(path, 'r', newline='') as f:
        return {parse_date(row[DATE]): row for row in csv.DictReader(f)}


def write_csv_rows(path: str, new_rows: list[dict]) -> tuple[date, date] | None:
    """Merge rows into an export file, replacing rows with the same date.

    Only the span between the first and last rows with data is kept, with empty rows filling any gaps inside it;
    a file with no data is not written. Returns the file's first and last dates, or None if it was not modified.
    """
    rows = read_csv_rows(path)
    rows.update({parse_date(r[DATE]): r for r in new_rows})
    data_days = [d for d, r in rows.items() if not is_empty_row(r)]
    if not data_days:
        return None
    first, last = min(data_days), max(data_days)

    out = io.StringIO()
    writer = csv.DictWriter(out, fieldnames=FIELDNAMES, extrasaction='ignore', lineterminator='\r\n')
    writer.writeheader()
    day = first
    while day <= last:
        writer.writerow({**rows.get(day, {}), DATE: format_date(day)})
        day += timedelta(days=1)
    content = out.getvalue()

    if os.path.exists(path):
        with open(path, 'r', newline='') as f:
            if f.read() == content:
                return None
    if os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, 'w', newline='') as f:
        f.write(content)
    return first, last


class _CallbackHandler(BaseHTTPRequestHandler):
    code = None

    def do_GET(self):
        params = parse_qs(urlparse(self.path).query)
        if 'code' in params:
            _CallbackHandler.code = params['code'][0]
            self.send_response(200)
            self.send_header('Content-Type', 'text/html')
            self.end_headers()
            self.wfile.write(
                b'<html><body><h1>Authorization successful!</h1><p>You can close this window.</p></body></html>')
        else:
            self.send_response(400)
            self.end_headers()

    def log_message(self, format, *args):
        pass


class Exporter:
    def __init__(self, client_id: str, client_secret: str):
        self.client_id = client_id
        self.client_secret = client_secret

    def run(self, export_file: str | None = None, output_dir: str = default_output_dir,
            num_days: int = 0, start_date: date | None = None, end_date: date | None = None,
            force: bool = False, sleep_staging_dir: str | None = None):
        """Export to export_file if given, else to monthly files <output_dir>/YYYY/oura_YYYYMM.csv."""
        if end_date is None:
            end_date = date.today()
        window_start = start_date or end_date - timedelta(days=max(1, num_days) - 1)

        def csv_path(day: date) -> str:
            return export_file or os.path.join(output_dir, f'{day:%Y}', f'oura_{day:%Y%m}.csv')

        if start_date is None:
            last_date = window_start - timedelta(days=1)
            if not force:
                for path in {csv_path(d) for d, _ in date_chunks(window_start, end_date, csv_path)}:
                    for day, row in read_csv_rows(path).items():
                        complete = all(row.get(f) for f in FIELDNAMES[1:])
                        if complete and day > last_date:
                            last_date = day
            # Refetch the most recent complete day, which may have gained a later sleep session
            start_date = max(last_date, window_start)

        if start_date > end_date and not sleep_staging_dir:
            print("No new data to export.")
            return

        token = self._authenticate()

        if start_date <= end_date:
            self._export_csv(token, csv_path, start_date, end_date)
        else:
            print("No new CSV data to export.")

        if sleep_staging_dir:
            self._export_sleep_staging(token, sleep_staging_dir, window_start, end_date, force)

    def _export_csv(self, token: dict, csv_path, start_date: date, end_date: date):
        """Fetch in chunks that never span two files, writing each file as soon as a chunk is fetched."""
        spans: dict[str, tuple[date, date]] = {}  # first and last dates of each modified file
        fetched_start: dict[str, date] = {}
        chunks = list(date_chunks(start_date, end_date, csv_path))
        for i, (chunk_start, chunk_end) in enumerate(chunks):
            path = csv_path(chunk_start)
            fetched_start.setdefault(path, chunk_start)
            span = write_csv_rows(path, self._fetch_data(token, chunk_start, chunk_end))
            if span is not None:
                spans[path] = span
            # Report a file once all of its chunks are done: the rows in it that this export covered
            if path in spans and (i + 1 == len(chunks) or csv_path(chunks[i + 1][0]) != path):
                first, last = max(spans[path][0], fetched_start[path]), min(spans[path][1], chunk_end)
                print(f'Exported {max(0, (last - first).days + 1)} total rows to {path}')
        if not spans:
            print("No new CSV data to export.")

    def _export_sleep_staging(self, token: dict, sleep_staging_dir: str, start_date: date, end_date: date,
                              force: bool):
        day_sessions: dict[str, list[dict]] = {}
        for chunk_start, chunk_end in date_chunks(start_date, end_date):
            params = {'start_date': chunk_start.isoformat(),
                      'end_date': (chunk_end + timedelta(days=1)).isoformat()}
            for s in self._api_get(token, 'sleep', params).get('data', []):
                if start_date.isoformat() <= s.get('day', '') <= end_date.isoformat():
                    day_sessions.setdefault(s['day'], []).append(s)
        sessions = [s for day in day_sessions.values() for s in night_sessions(day)]

        # Rows grouped by OSCAR (noon-to-noon) day, keyed by Start of Night
        days: dict[date, dict[str, str]] = {}
        for s in sessions:
            staging = zeo_sleep_staging(s)
            if staging is None:
                continue
            start, row = staging
            days.setdefault(oscar_day(start), {})[row.split(',', 1)[0]] = row

        # Existing days are assumed complete, except the most recent, which may still gain sessions (e.g. a nap)
        existing_days = []
        if os.path.isdir(sleep_staging_dir):
            for name in os.listdir(sleep_staging_dir):
                if re.fullmatch(r'\d{8}\.csv', name):
                    existing_days.append(datetime.strptime(name[:8], '%Y%m%d').date())
        latest_day = max(existing_days, default=None)

        # An Oura day's night belongs to the OSCAR day before it, so these day files are fully covered by the fetch
        covered = set()
        day = start_date
        while day <= end_date:
            covered.add(day - timedelta(days=1))
            day += timedelta(days=1)

        count = 0
        for day in sorted(set(days) | (covered if force else set())):
            path = os.path.join(sleep_staging_dir, day.strftime('%Y%m%d') + '.csv')
            exists = os.path.exists(path)
            fetched = days.get(day, {})
            if force and day in covered:
                # Rebuild from scratch, dropping sessions that are no longer selected
                if not fetched:
                    if exists:
                        os.remove(path)
                        print(f'Removed {path} (no overnight sleep)')
                    continue
                rows, new_rows = {}, fetched
            elif exists and not force and day != latest_day:
                continue
            else:
                rows = read_zeo_rows(path) if exists else {}
                new_rows = fetched if force else {k: v for k, v in fetched.items() if k not in rows}
                if not new_rows:
                    continue
            os.makedirs(sleep_staging_dir, exist_ok=True)
            write_zeo_rows(path, rows | new_rows)
            for key in sorted(new_rows):
                print(f'Wrote sleep staging for {key} to {path}')
            count += len(new_rows)
        if count:
            print(f'Exported {count} sleep staging sessions to {sleep_staging_dir}')
        else:
            print('No new sleep staging data to export.')

    def _authenticate(self) -> dict:
        if os.path.exists(TOKEN_FILE):
            with open(TOKEN_FILE, 'r') as f:
                token = json.load(f)
            if 'refresh_token' in token:
                refreshed = self._refresh_token(token['refresh_token'])
                if refreshed:
                    return refreshed
        return self._oauth_flow()

    def _oauth_flow(self) -> dict:
        state = secrets.token_urlsafe(16)
        auth_url = AUTH_URL + '?' + urlencode({
            'response_type': 'code',
            'client_id': self.client_id,
            'redirect_uri': REDIRECT_URI,
            'scope': 'daily sleep spo2',
            'state': state,
        })
        print("Opening browser for Oura authorization...")
        webbrowser.open(auth_url)

        _CallbackHandler.code = None
        # noinspection PyTypeChecker
        server = HTTPServer(('localhost', 8080), _CallbackHandler)
        while _CallbackHandler.code is None:
            server.handle_request()

        response = requests.post(TOKEN_URL, data={
            'grant_type': 'authorization_code',
            'code': _CallbackHandler.code,
            'redirect_uri': REDIRECT_URI,
            'client_id': self.client_id,
            'client_secret': self.client_secret,
        })
        response.raise_for_status()
        token = response.json()
        self._save_token(token)
        return token

    # noinspection PyBroadException
    def _refresh_token(self, refresh_token: str) -> dict:
        try:
            response = requests.post(TOKEN_URL, data={
                'grant_type': 'refresh_token',
                'refresh_token': refresh_token,
                'client_id': self.client_id,
                'client_secret': self.client_secret,
            })
            response.raise_for_status()
            token = response.json()
            self._save_token(token)
            return token
        except Exception:
            return {}

    @staticmethod
    def _save_token(token: dict):
        with open(TOKEN_FILE, 'w') as f:
            json.dump(token, f)

    @staticmethod
    def _api_get(token: dict, endpoint: str, params: dict) -> dict:
        headers = {'Authorization': f"Bearer {token['access_token']}"}
        response = requests.get(f"{API_BASE}/{endpoint}", headers=headers, params=params)
        response.raise_for_status()
        return response.json()

    def _fetch_data(self, token: dict, start_date: date, end_date: date) -> list[dict]:
        params = {'start_date': start_date.isoformat(), 'end_date': (end_date + timedelta(days=1)).isoformat()}

        readiness = {r['day']: r for r in self._api_get(token, 'daily_readiness', params).get('data', [])}
        sleep_scores = {r['day']: r for r in self._api_get(token, 'daily_sleep', params).get('data', [])}
        spo2 = {r['day']: r for r in self._api_get(token, 'daily_spo2', params).get('data', [])}
        activity = {r['day']: r for r in self._api_get(token, 'daily_activity', params).get('data', [])}

        # Merge each day's overnight sleep sessions (by Oura's day assignment)
        day_sessions: dict[str, list[dict]] = {}
        for s in self._api_get(token, 'sleep', params).get('data', []):
            if s.get('day'):
                day_sessions.setdefault(s['day'], []).append(s)
        sleep_sessions = {day: combine_sessions(night_sessions(sessions)) for day, sessions in day_sessions.items()}

        def duration(seconds):
            if seconds is None:
                return None
            return round(seconds / 60)

        rows = []
        current = start_date
        while current <= end_date:
            day = current.isoformat()
            r = readiness.get(day, {})
            sc = sleep_scores.get(day, {})
            sl = sleep_sessions.get(day, {})
            sp = spo2.get(day, {})
            act = activity.get(day, {})

            sleep_eff = None
            restless_periods = None
            awakenings = None
            total_sleep = sl.get('total_sleep_duration')
            time_in_bed = sl.get('time_in_bed')
            if isinstance(total_sleep, Number) and isinstance(time_in_bed, Number):
                sleep_eff = round(100 * total_sleep / time_in_bed, 1)
                restless_periods = sl.get('restless_periods')
                if restless_periods is not None:
                    restless_periods = round(restless_periods / (time_in_bed / 3600), 2) # periods per hour
                awakenings = sl.get('awakenings')
                if awakenings is not None:
                    awakenings = round(awakenings / (time_in_bed / 3600), 2) # awakenings per hour

            rows.append({
                DATE: format_date(current),
                READINESS_SCORE: r.get('score'),
                SLEEP_SCORE: sc.get('score'),
                RHR: sl.get('lowest_heart_rate'),
                AVG_RHR: sl.get('average_heart_rate'),
                HRV: sl.get('average_hrv'),
                SPO2: (sp.get('spo2_percentage') or {}).get('average') or None,  # Oura reports 0 for no data
                RESP_RATE: sl.get('average_breath'),
                BDI: sp.get('breathing_disturbance_index'),
                AWAKE: duration(sl.get('awake_time')),
                SLEEP_EFFICIENCY: sleep_eff,
                RESTLESS: restless_periods,
                AWAKENINGS: awakenings,
                ACTIVITY_SCORE: act.get('score') or None,  # 0 means no data (e.g. ring not worn)
                TIME_IN_BED: duration(sl.get('time_in_bed')),
                SLEEP_TIME: duration(sl.get('total_sleep_duration')),
                DEEP_SLEEP: duration(sl.get('deep_sleep_duration')),
                REM_SLEEP: duration(sl.get('rem_sleep_duration')),
                LATENCY: duration(sl.get('latency')),
                TEMP: r.get('temperature_deviation')
            })
            current += timedelta(days=1)

        return rows

    def debug(self):
        from pprint import pprint

        token = self._authenticate()
        start = date.today() - timedelta(days=1)
        raw = self._api_get(token, 'sleep', {'start_date': start.isoformat(), 'end_date': date.today().isoformat()})
        pprint(raw)


if __name__ == '__main__':
    load_dotenv()
    env_client_id = os.getenv('OURA_CLIENT_ID')
    env_client_secret = os.getenv('OURA_CLIENT_SECRET')
    if not env_client_id or not env_client_secret:
        raise SystemExit("OURA_CLIENT_ID and OURA_CLIENT_SECRET must be set in .env")

    parser = ArgumentParser('Personal Oura Data Exporter')
    parser.add_argument('-f', '--file',
                        help='Export everything to this single file (default: monthly files in the output directory)')
    parser.add_argument('-o', '--output_dir', default=default_output_dir,
                        help=f'Directory for monthly files YYYY/oura_YYYYMM.csv (default {default_output_dir})')
    parser.add_argument('-n', '--num_days', type=int, default=default_num_days,
                        help=f'Maximum days to export (default {default_num_days}, ignored if start date set)')
    parser.add_argument('-s', '--start_date', type=parse_date,
                        help='Start date in yyyy-mm-dd or mm/dd/yyyy format (inclusive, optional)')
    parser.add_argument('-e', '--end_date', type=parse_date,
                        help='End date in yyyy-mm-dd or mm/dd/yyyy format (inclusive, optional)')
    parser.add_argument('--force', action='store_true', help='Replace existing data if present')
    parser.add_argument('--sleep_staging_dir', default=os.getenv('OURA_SLEEP_STAGING_DIR'),
                        help='Base directory for Zeo-format sleep staging files '
                             '(default OURA_SLEEP_STAGING_DIR from .env; omitted if not set)')
    parser.add_argument('--debug', action='store_true',
                        help='Print raw sleep API response for the most recent day and exit')
    args = parser.parse_args()

    exporter = Exporter(env_client_id, env_client_secret)

    if args.debug:
        exporter.debug()
    else:
        exporter.run(args.file, args.output_dir, args.num_days, args.start_date, args.end_date, args.force,
                     args.sleep_staging_dir)
