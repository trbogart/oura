import csv
import json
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
default_export_file = 'oura.csv'
default_num_days = 30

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

    def run(self, export_file: str,
            num_days: int = 0, start_date: date | None = None, end_date: date | None = None,
            force: bool = False, exclude_empty: bool = False):
        if end_date is None:
            end_date = date.today()

        if start_date is None:
            last_date = end_date - timedelta(days=max(1, num_days))
            if not force and os.path.exists(export_file):
                with open(export_file, 'r') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        day = parse_date(row[DATE])
                        complete = all(row.get(f) for f in FIELDNAMES[1:])
                        if complete and day > last_date:
                            last_date = day
            start_date = last_date + timedelta(days=1)

        if start_date > end_date:
            print("No new data to export.")
            return

        token = self._authenticate()

        rows = []
        while start_date <= end_date:
            duration = end_date - start_date
            if duration.days > api_max_days:
                call_end_date = start_date + timedelta(days=api_max_days - 1)
            else:
                call_end_date = end_date
            batch = self._fetch_data(token, start_date, call_end_date, exclude_empty)
            if len(batch) > 1:
                print(f"Adding {len(batch)} rows between {start_date} and {call_end_date}")
            elif len(batch) == 1:
                print(f'Adding 1 row on {start_date}')
            start_date = call_end_date + timedelta(days=1)
            rows.extend(batch)
        self._write_csv(rows, export_file)
        print(f'Exported {len(rows)} total rows to {export_file}')
        if rows:
            print('Latest day:')
            for key, value in rows[-1].items():
                print(f'  {key}: {value}')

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

    def _fetch_data(self, token: dict, start_date: date, end_date: date, exclude_empty: bool) -> list[dict]:
        params = {'start_date': start_date.isoformat(), 'end_date': (end_date + timedelta(days=1)).isoformat()}

        readiness = {r['day']: r for r in self._api_get(token, 'daily_readiness', params).get('data', [])}
        sleep_scores = {r['day']: r for r in self._api_get(token, 'daily_sleep', params).get('data', [])}
        spo2 = {r['day']: r for r in self._api_get(token, 'daily_spo2', params).get('data', [])}
        activity = {r['day']: r for r in self._api_get(token, 'daily_activity', params).get('data', [])}

        # Pick the longest sleep session per day (type=long_sleep preferred)
        sleep_sessions: dict[str, dict] = {}
        for s in self._api_get(token, 'sleep', params).get('data', []):
            day = s.get('day')
            if not day:
                continue
            existing = sleep_sessions.get(day)
            prefer = (
                    existing is None
                    or (s.get('type') == 'long_sleep' and existing.get('type') != 'long_sleep')
                    or (s.get('type') == existing.get('type')
                        and (s.get('total_sleep_duration') or 0) > (existing.get('total_sleep_duration') or 0))
            )
            if prefer:
                sleep_sessions[day] = s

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
                awakenings = count_awakenings(sl.get('sleep_phase_30_sec'))
                if awakenings is not None:
                    awakenings = round(awakenings / (time_in_bed / 3600), 2) # awakenings per hour

            if not exclude_empty or r or sc or sl or sp:
                rows.append({
                    DATE: format_date(current),
                    READINESS_SCORE: r.get('score'),
                    SLEEP_SCORE: sc.get('score'),
                    RHR: sl.get('lowest_heart_rate'),
                    AVG_RHR: sl.get('average_heart_rate'),
                    HRV: sl.get('average_hrv'),
                    SPO2: sp.get('spo2_percentage', {}).get('average'),
                    RESP_RATE: sl.get('average_breath'),
                    BDI: sp.get('breathing_disturbance_index'),
                    AWAKE: duration(sl.get('awake_time')),
                    SLEEP_EFFICIENCY: sleep_eff,
                    RESTLESS: restless_periods,
                    AWAKENINGS: awakenings,
                    ACTIVITY_SCORE: act.get('score'),
                    TIME_IN_BED: duration(sl.get('time_in_bed')),
                    SLEEP_TIME: duration(sl.get('total_sleep_duration')),
                    DEEP_SLEEP: duration(sl.get('deep_sleep_duration')),
                    REM_SLEEP: duration(sl.get('rem_sleep_duration')),
                    LATENCY: duration(sl.get('latency')),
                    TEMP: r.get('temperature_deviation')
                })
            current += timedelta(days=1)

        return rows

    @staticmethod
    def _write_csv(new_rows: list[dict], export_file: str):
        new_dates = {parse_date(r[DATE]) for r in new_rows}
        existing_rows = []
        if os.path.exists(export_file):
            with open(export_file, 'r') as f:
                for row in csv.DictReader(f):
                    day = parse_date(row[DATE])
                    if day not in new_dates:
                        row[DATE] = format_date(day)
                        existing_rows.append(row)

        all_rows = sorted(existing_rows + new_rows, key=lambda r: parse_date(r[DATE]))
        with open(export_file, 'w', newline='') as f:
            writer = csv.DictWriter(f, fieldnames=FIELDNAMES, extrasaction='ignore')
            writer.writeheader()
            writer.writerows(all_rows)

    def debug(self):
        from pprint import pprint

        token = self._authenticate()
        start = date.today() - timedelta(days=1)
        raw = self._api_get(token, 'sleep', {'start_date': start.isoformat(), 'end_date': date.today().isoformat()})
        pprint(raw)


if __name__ == '__main__':
    load_dotenv()
    env_client_id = os.getenv('CLIENT_ID')
    env_client_secret = os.getenv('CLIENT_SECRET')
    if not env_client_id or not env_client_secret:
        raise SystemExit("CLIENT_ID and CLIENT_SECRET must be set in .env")

    parser = ArgumentParser('Personal Oura Data Exporter')
    parser.add_argument('-f', '--file', default=default_export_file,
                        help=f'Export file (default {default_export_file})')
    parser.add_argument('-n', '--num_days', type=int, default=default_num_days,
                        help=f'Maximum days to export (default {default_num_days}, ignored if start date set)')
    parser.add_argument('-s', '--start_date', type=parse_date,
                        help='Start date in yyyy-mm-dd or mm/dd/yyyy format (inclusive, optional)')
    parser.add_argument('-e', '--end_date', type=parse_date,
                        help='End date in yyyy-mm-dd or mm/dd/yyyy format (inclusive, optional)')
    parser.add_argument('--exclude_empty', action='store_true', help='Exclude empty rows')
    parser.add_argument('--force', action='store_true', help='Replace existing data if present')
    parser.add_argument('--debug', action='store_true',
                        help='Print raw sleep API response for the most recent day and exit')
    args = parser.parse_args()

    exporter = Exporter(env_client_id, env_client_secret)

    if args.debug:
        exporter.debug()
    else:
        exporter.run(args.file, args.num_days, args.start_date, args.end_date, args.force, args.exclude_empty)
