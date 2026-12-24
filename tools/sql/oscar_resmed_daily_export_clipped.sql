-- OSCAR 2.2.0 daily export for ResMed Air10 / Air11 (CPAP, AutoSet, Bilevel-S, VPAPauto, ASV, ASVAuto)
-- One row per OSCAR day (noon to noon). Gaps of up to 7 nights without a qualifying session are
-- filled with rows holding only the date and zero session counts. Longer gaps are left out.
-- Oximetry is clipped to the night's CPAP sessions, using the individual samples. This needs
-- uncompressed session data (OSCAR's default); compressed nights have null oximetry columns.
WITH RECURSIVE
-- CPAP sessions with their machine-scored event counts, used only to spot duplicate imports
cpap_event_counts AS MATERIALIZED (
  SELECT
    s.id, s.start_time, s.duration,
    ROUND(SUM(CASE WHEN LOWER(c.channel_code) = 'obstructive' THEN sc.count ELSE 0 END)) as oa,
    ROUND(SUM(CASE WHEN LOWER(c.channel_code) = 'apnea' THEN sc.count ELSE 0 END)) as ua,
    ROUND(SUM(CASE WHEN LOWER(c.channel_code) = 'hypopnea' THEN sc.count ELSE 0 END)) as h,
    ROUND(SUM(CASE WHEN LOWER(c.channel_code) = 'clearairway' THEN sc.count ELSE 0 END)) as ca,
    ROUND(SUM(CASE WHEN LOWER(c.channel_code) = 'rera' THEN sc.count ELSE 0 END)) as rera
  FROM sessions s
  JOIN machines m ON m.id = s.machine_id
  LEFT JOIN session_channels sc ON sc.session_id = s.id
  LEFT JOIN channels c ON sc.channel_id = c.channel_id AND sc.profile_id = c.profile_id
  WHERE s.enabled = 1
    AND m.machine_type = 1  -- CPAP
    -- Same 30 minute minimum as day_sessions, so an excluded session never hides another one
    AND s.duration >= 1800000
    AND m.profile_id = #PROFILE_ID
  GROUP BY s.id, s.start_time, s.duration
),
-- Every session (CPAP or oximeter) in the date range, without duplicate imports
candidate_sessions AS MATERIALIZED (
  SELECT
    s.id,
    s.start_time,
    s.duration,
    m.machine_type,
    COALESCE(m.model, '') as model,
    date((s.start_time / 1000) - 43200, 'unixepoch', 'localtime') as oscar_date
  FROM sessions s
  JOIN machines m ON m.id = s.machine_id
  WHERE m.profile_id = #PROFILE_ID
    AND m.machine_type IN (1, 2)  -- CPAP, oximeter
    AND s.enabled = 1
    -- Exclude sessions shorter than 30 minutes (30 min * 60 sec * 1000 ms = 1,800,000 ms)
    AND s.duration >= 1800000
    AND date((s.start_time / 1000) - 43200, 'unixepoch', 'localtime') BETWEEN #START_DATE AND #END_DATE
    -- Exclude duplicate imports of a CPAP session (time zone or clock correction differences).
    -- A duplicate starts within 61 minutes of the original (1 hour plus rounding), has the same
    -- length to within 5 seconds, and has identical event counts. The earlier copy is kept.
    AND NOT EXISTS (
      SELECT 1
      FROM cpap_event_counts cur
      JOIN cpap_event_counts other
        ON other.start_time BETWEEN cur.start_time - 3660000 AND cur.start_time
       AND (other.start_time < cur.start_time OR other.id < cur.id)
       AND ABS(other.duration - cur.duration) <= 5000
       AND other.oa = cur.oa AND other.ua = cur.ua AND other.h = cur.h
       AND other.ca = cur.ca AND other.rera = cur.rera
      WHERE cur.id = s.id
    )
),
-- OSCAR shows only one CPAP machine per day. If a night has sessions from two CPAP models, use
-- the one that scored the most events, then the one with the most hours.
night_models AS (
  SELECT
    cs.oscar_date, cs.model,
    ROW_NUMBER() OVER (
      PARTITION BY cs.oscar_date
      ORDER BY SUM(c.oa + c.ua + c.h + c.ca + c.rera) DESC, SUM(cs.duration) DESC, cs.model
    ) as rn
  FROM candidate_sessions cs
  JOIN cpap_event_counts c ON c.id = cs.id
  GROUP BY cs.oscar_date, cs.model
),
day_sessions AS MATERIALIZED (
  SELECT cs.id, cs.start_time, cs.duration, cs.machine_type, cs.oscar_date
  FROM candidate_sessions cs
  LEFT JOIN night_models nm ON nm.oscar_date = cs.oscar_date AND nm.model = cs.model AND nm.rn = 1
  WHERE cs.machine_type = 2 OR nm.rn = 1
),
-- Hours come from the sessions themselves, so summary-only nights (no detailed data) have them too
session_days AS MATERIALIZED (
  SELECT
    oscar_date,
    SUM(machine_type = 1) as cpap_sessions,
    SUM(CASE WHEN machine_type = 1 THEN duration ELSE 0 END) / 3600000.0 as mask_on_hours
  FROM day_sessions
  GROUP BY oscar_date
),
-- Nights when the oximeter and CPAP clocks disagree: minutes to add to the oximeter's times
oximeter_shift (first_date, last_date, minutes) AS (
  VALUES ('2026-10-08', '2026-10-31', 60)
),
-- Oximetry sessions with the parts that overlap a CPAP session, in the oximeter's own time
oxi_parts AS MATERIALIZED (
  SELECT
    o.oscar_date, o.id as session_id,
    MAX(o.start_time, c.start_time - o.shift) as part_start,
    MIN(o.start_time + o.duration, c.start_time + c.duration - o.shift) as part_end
  FROM (
    SELECT ds.*,
      CASE WHEN ds.machine_type = 2 THEN COALESCE(
        (SELECT x.minutes FROM oximeter_shift x WHERE ds.oscar_date BETWEEN x.first_date AND x.last_date), 0)
      ELSE 0 END * 60000 as shift
    FROM day_sessions ds
    WHERE EXISTS (SELECT 1 FROM session_channels sc JOIN channels ch
                    ON ch.channel_id = sc.channel_id AND ch.profile_id = sc.profile_id
                  WHERE sc.session_id = ds.id AND LOWER(ch.channel_code) = 'spo2')
  ) o
  JOIN day_sessions c ON c.oscar_date = o.oscar_date AND c.machine_type = 1
   AND c.start_time - o.shift < o.start_time + o.duration
   AND c.start_time + c.duration - o.shift > o.start_time
),
oxi_days AS MATERIALIZED (
  SELECT oscar_date, COUNT(DISTINCT session_id) as oxi_sessions
  FROM oxi_parts
  GROUP BY oscar_date
),
-- Raw oximetry lists. Values are 16-bit and event times 32-bit little-endian integers.
oxi_lists AS MATERIALIZED (
  SELECT
    o.oscar_date, o.session_id, el.id as list_id, LOWER(ch.channel_code) as code,
    el.event_type, el.first_time, el.rate, el.gain, el.count,
    ed.data_blob, ed.time_blob
  FROM (SELECT DISTINCT oscar_date, session_id FROM oxi_parts) o
  JOIN event_lists el ON el.session_id = o.session_id
  JOIN channels ch ON ch.channel_id = el.channel_id AND ch.profile_id = el.profile_id
  JOIN event_data ed ON ed.eventlist_id = el.id
  WHERE LOWER(ch.channel_code) IN ('spo2', 'pulse', 'pulsechange', 'spo2drop', 'o2drop')
),
digits AS MATERIALIZED (
  SELECT 0 as i UNION ALL SELECT i + 1 FROM digits WHERE i < 255
),
-- Split the lists into blocks of 256 samples first, which is much faster than reading them whole
oxi_blocks AS MATERIALIZED (
  SELECT
    l.oscar_date, l.session_id, l.list_id, l.code, l.event_type, l.first_time, l.rate, l.gain,
    (a.i * 256 + b.i) * 256 as block_start,
    MIN(256, l.count - (a.i * 256 + b.i) * 256) as block_count,
    HEX(SUBSTR(l.data_blob, (a.i * 256 + b.i) * 512 + 1, 512)) as data_hex,
    HEX(SUBSTR(l.time_blob, (a.i * 256 + b.i) * 1024 + 1, 1024)) as time_hex
  FROM oxi_lists l
  JOIN digits a ON a.i <= (l.count - 1) / 65536
  JOIN digits b ON (a.i * 256 + b.i) * 256 < l.count
  WHERE l.data_blob IS NOT NULL AND (l.event_type = 0 OR l.time_blob IS NOT NULL)
),
oxi_samples AS MATERIALIZED (
  SELECT
    k.oscar_date, k.session_id, k.list_id, k.code, k.event_type, k.rate, k.gain,
    k.block_start + d.i as n,
    (INSTR('0123456789ABCDEF', SUBSTR(k.data_hex, d.i * 4 + 1, 1)) - 1) * 16
      + (INSTR('0123456789ABCDEF', SUBSTR(k.data_hex, d.i * 4 + 2, 1)) - 1)
      + (INSTR('0123456789ABCDEF', SUBSTR(k.data_hex, d.i * 4 + 3, 1)) - 1) * 4096
      + (INSTR('0123456789ABCDEF', SUBSTR(k.data_hex, d.i * 4 + 4, 1)) - 1) * 256 as raw,
    k.first_time + CASE WHEN k.event_type = 0 THEN CAST((k.block_start + d.i) * k.rate AS INTEGER) ELSE
      (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 1, 1)) - 1) * 16
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 2, 1)) - 1)
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 3, 1)) - 1) * 4096
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 4, 1)) - 1) * 256
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 5, 1)) - 1) * 1048576
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 6, 1)) - 1) * 65536
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 7, 1)) - 1) * 268435456
      + (INSTR('0123456789ABCDEF', SUBSTR(k.time_hex, d.i * 8 + 8, 1)) - 1) * 16777216
    END as time
  FROM oxi_blocks k
  JOIN digits d ON d.i < k.block_count
),
-- Each reading lasts until the next one (event lists) or for one sample period (waveforms)
oxi_readings AS (
  SELECT
    oscar_date, session_id, code, ROUND(raw * gain, 4) as value, time as start_ms,
    CASE WHEN event_type = 0 THEN time + rate
         ELSE COALESCE(LEAD(time) OVER (PARTITION BY list_id ORDER BY n), time) END as end_ms
  FROM oxi_samples
  WHERE code IN ('spo2', 'pulse')
),
oxi_histogram AS MATERIALIZED (
  SELECT r.oscar_date, r.code, r.value,
    SUM(MIN(r.end_ms, p.part_end) - MAX(r.start_ms, p.part_start)) / 1000.0 as seconds
  FROM oxi_readings r
  JOIN oxi_parts p ON p.session_id = r.session_id AND r.start_ms < p.part_end AND r.end_ms > p.part_start
  WHERE r.value > 0
  GROUP BY r.oscar_date, r.code, r.value
),
oxi_stats AS MATERIALIZED (
  SELECT oscar_date,
    MIN(CASE WHEN code = 'spo2' THEN value END) as spo2_min,
    SUM(CASE WHEN code = 'spo2' THEN value * seconds END) / SUM(CASE WHEN code = 'spo2' THEN seconds END) as spo2_avg,
    MIN(CASE WHEN code = 'pulse' THEN value END) as pulse_min
  FROM oxi_histogram
  GROUP BY oscar_date
),
-- Null when the night's lists could not be read, zero when they hold no events
oxi_events AS MATERIALIZED (
  SELECT d.oscar_date,
    COALESCE(SUM(s.code = 'pulsechange'), 0) as pc_count,
    COALESCE(SUM(s.code IN ('spo2drop', 'o2drop')), 0) as sd_count
  FROM oxi_stats d
  LEFT JOIN (
    SELECT e.oscar_date, e.code
    FROM oxi_samples e
    JOIN oxi_parts p ON p.session_id = e.session_id AND e.time >= p.part_start AND e.time < p.part_end
    WHERE e.code IN ('pulsechange', 'spo2drop', 'o2drop')
  ) s ON s.oscar_date = d.oscar_date
  GROUP BY d.oscar_date
),
channel_rows AS MATERIALIZED (
  SELECT
    d.oscar_date, d.id as session_id, d.duration,
    sc.id as sc_id, sc.channel_id, sc.count, sc.sum, sc.gain,
    LOWER(c.channel_code) as code,
    -- Statistics are only meaningful when the channel recorded something
    CASE WHEN sc.count > 0 THEN sc.wavg END as wavg,
    CASE WHEN sc.count > 0 THEN sc.min END as min,
    MAX(CASE WHEN LOWER(c.channel_code) = 'ipap' AND sc.count > 0 THEN 1 ELSE 0 END)
      OVER (PARTITION BY d.id) as has_ipap
  FROM day_sessions d
  JOIN session_channels sc ON sc.session_id = d.id
  JOIN channels c ON c.channel_id = sc.channel_id AND c.profile_id = sc.profile_id
  WHERE LOWER(c.channel_code) IN (
    'obstructive', 'clearairway', 'hypopnea', 'apnea', 'rera',
    'userflag1', 'userflag2',
    'steadybreathing', 'steadybreathingspan',
    'pressure', 'ipap', 'epap', 'leak', 'flg', 'snore',
    'minutevent', 'tgmv', 'tidalvolume', 'resprate', 'ti', 'te', 'csr',
    'rmvent_spontcyc', 'rmvent_sponttrig'
  )
),
-- One Pressure/IPAP series per session. Air10/11 record IPAP in the Pressure channel in
-- bilevel modes; a separate IPAP channel is used instead if the session has one.
chans AS MATERIALIZED (
  SELECT
    oscar_date, session_id, duration, sc_id, channel_id, count, sum, gain, wavg, min,
    CASE WHEN code = 'ipap' THEN 'pressure' ELSE code END as code
  FROM channel_rows
  WHERE code NOT IN ('pressure', 'ipap')
     OR code = CASE WHEN has_ipap = 1 THEN 'ipap' ELSE 'pressure' END
),
daily AS MATERIALIZED (
  SELECT
    oscar_date,
    -- 1 when the day has detailed CPAP data, not just summary data
    MAX(code = 'pressure' AND wavg IS NOT NULL) as has_detail,
    -- Event counts (from enabled sessions >= 30 mins only). Rounded after summing because
    -- OSCAR 2.2.0 keeps fractional estimates for summary-only sessions.
    CAST(ROUND(SUM(CASE WHEN code = 'obstructive' THEN count ELSE 0 END)) AS INTEGER) as oa_count,
    CAST(ROUND(SUM(CASE WHEN code = 'apnea' THEN count ELSE 0 END)) AS INTEGER) as ua_count,
    CAST(ROUND(SUM(CASE WHEN code = 'hypopnea' THEN count ELSE 0 END)) AS INTEGER) as h_count,
    CAST(ROUND(SUM(CASE WHEN code = 'clearairway' THEN count ELSE 0 END)) AS INTEGER) as ca_count,
    CAST(ROUND(SUM(CASE WHEN code = 'rera' THEN count ELSE 0 END)) AS INTEGER) as rera_count,
    CAST(ROUND(SUM(CASE WHEN code = 'userflag1' THEN count ELSE 0 END)) AS INTEGER) as uf1_count,
    CAST(ROUND(SUM(CASE WHEN code = 'userflag2' THEN count ELSE 0 END)) AS INTEGER) as uf2_count,
    -- An event's value is its length in seconds, so sum = total seconds.
    -- Same events as "Total time in apnea" on OSCAR's Daily page (OA + UA + H + CA).
    SUM(CASE WHEN code IN ('obstructive', 'apnea', 'hypopnea', 'clearairway') THEN sum ELSE 0 END) as apnea_seconds,
    -- Cheyne-Stokes spans are stored the same way
    SUM(CASE WHEN code = 'csr' THEN sum ELSE 0 END) as csr_seconds,
    -- Steady Breathing: flagged seconds / seconds in sessions where OSCAR calculated it
    SUM(CASE WHEN code = 'steadybreathingspan' THEN sum ELSE 0 END) as steady_seconds,
    SUM(CASE WHEN code = 'steadybreathing' THEN duration END) / 1000.0 as steady_total_seconds,
    -- Averages, weighted by session duration
    SUM(CASE WHEN code = 'pressure' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'pressure' AND wavg IS NOT NULL THEN duration END), 0) as pressure_avg,
    SUM(CASE WHEN code = 'epap' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'epap' AND wavg IS NOT NULL THEN duration END), 0) as epap_avg,
    SUM(CASE WHEN code = 'leak' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'leak' AND wavg IS NOT NULL THEN duration END), 0) as leak_avg,
    SUM(CASE WHEN code = 'flg' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'flg' AND wavg IS NOT NULL THEN duration END), 0) as fl_avg,
    SUM(CASE WHEN code = 'snore' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'snore' AND wavg IS NOT NULL THEN duration END), 0) as snore_avg,
    SUM(CASE WHEN code = 'rmvent_spontcyc' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'rmvent_spontcyc' AND wavg IS NOT NULL THEN duration END), 0) as spontcyc_avg,
    SUM(CASE WHEN code = 'rmvent_sponttrig' THEN wavg * duration END)
      / NULLIF(SUM(CASE WHEN code = 'rmvent_sponttrig' AND wavg IS NOT NULL THEN duration END), 0) as sponttrig_avg,
    -- Minimums
    MIN(CASE WHEN code = 'pressure' THEN min END) as pressure_min,
    MIN(CASE WHEN code = 'epap' THEN min END) as epap_min,
    MIN(CASE WHEN code = 'rmvent_spontcyc' THEN min END) as spontcyc_min,
    MIN(CASE WHEN code = 'rmvent_sponttrig' THEN min END) as sponttrig_min
  FROM chans
  GROUP BY oscar_date
),
-- Seconds spent at each value, pooled over the day's sessions.
-- Despite its name, time_ms holds seconds for event-type lists (event_type 1: all ResMed
-- trend and oximetry data) and milliseconds for waveform-type lists (event_type 0: some
-- other oximeters).
histogram AS MATERIALIZED (
  SELECT
    x.oscar_date, x.code,
    ROUND(v.value * x.gain, 4) as value,
    SUM(CASE WHEN x.list_type = 0 THEN v.time_ms / 1000.0 ELSE v.time_ms END) as seconds
  FROM (
    SELECT ch.*,
      (SELECT MIN(el.event_type) FROM event_lists el
       WHERE el.session_id = ch.session_id AND el.channel_id = ch.channel_id) as list_type
    FROM chans ch
    WHERE ch.code IN ('pressure', 'epap', 'leak', 'flg', 'minutevent', 'tgmv', 'tidalvolume',
                      'resprate', 'ti', 'te', 'rmvent_spontcyc', 'rmvent_sponttrig')
  ) x
  JOIN session_channel_values v ON v.session_channel_id = x.sc_id
  GROUP BY x.oscar_date, x.code, ROUND(v.value * x.gain, 4)
  UNION ALL
  SELECT oscar_date, code, value, seconds FROM oxi_histogram
),
cumulative AS (
  SELECT
    oscar_date, code, value, seconds,
    SUM(seconds) OVER (PARTITION BY oscar_date, code ORDER BY value) as cum_seconds,
    SUM(seconds) OVER (PARTITION BY oscar_date, code) as total_seconds,
    -- The same without zeros, which are oximeter dropouts
    SUM(CASE WHEN value > 0 THEN seconds ELSE 0 END) OVER (PARTITION BY oscar_date, code ORDER BY value) as cum_read,
    SUM(CASE WHEN value > 0 THEN seconds ELSE 0 END) OVER (PARTITION BY oscar_date, code) as total_read
  FROM histogram
),
-- Time-weighted percentiles, the way OSCAR's Daily page calculates them
percentiles AS (
  SELECT
    oscar_date, code,
    MIN(CASE WHEN cum_seconds > total_seconds * 0.05 THEN value END) as p05,
    MIN(CASE WHEN value > 0 AND cum_read > total_read * 0.05 THEN value END) as p05_read,
    MIN(CASE WHEN cum_seconds > total_seconds * 0.50 THEN value END) as med,
    MIN(CASE WHEN cum_seconds > total_seconds * 0.95 THEN value END) as p95,
    MIN(CASE WHEN cum_seconds > total_seconds * 0.995 THEN value END) as p995,
    SUM(CASE WHEN value > 0 THEN seconds ELSE 0 END) as seconds_read,
    SUM(CASE WHEN value > 0 AND value < 90 THEN seconds ELSE 0 END) as seconds_below_90,
    SUM(CASE WHEN value > 0 AND value < 94 THEN seconds ELSE 0 END) as seconds_below_94
  FROM cumulative
  GROUP BY oscar_date, code
),
pct AS MATERIALIZED (
  SELECT
    oscar_date,
    MAX(CASE WHEN code = 'pressure' THEN med END) as pressure_med,
    MAX(CASE WHEN code = 'pressure' THEN p95 END) as pressure_95th,
    MAX(CASE WHEN code = 'epap' THEN med END) as epap_med,
    MAX(CASE WHEN code = 'epap' THEN p95 END) as epap_95th,
    MAX(CASE WHEN code = 'minutevent' THEN p05 END) as mv_5th,
    MAX(CASE WHEN code = 'minutevent' THEN med END) as mv_med,
    MAX(CASE WHEN code = 'minutevent' THEN p95 END) as mv_95th,
    MAX(CASE WHEN code = 'minutevent' THEN p995 END) as mv_995th,
    MAX(CASE WHEN code = 'tgmv' THEN med END) as target_mv_med,
    MAX(CASE WHEN code = 'tidalvolume' THEN p05 END) as tv_5th,
    MAX(CASE WHEN code = 'tidalvolume' THEN med END) as tv_med,
    MAX(CASE WHEN code = 'tidalvolume' THEN p95 END) as tv_95th,
    MAX(CASE WHEN code = 'tidalvolume' THEN p995 END) as tv_995th,
    MAX(CASE WHEN code = 'resprate' THEN p05 END) as rr_5th,
    MAX(CASE WHEN code = 'resprate' THEN med END) as rr_med,
    MAX(CASE WHEN code = 'resprate' THEN p95 END) as rr_95th,
    MAX(CASE WHEN code = 'rmvent_spontcyc' THEN med END) as spontcyc_med,
    MAX(CASE WHEN code = 'rmvent_sponttrig' THEN med END) as sponttrig_med,
    MAX(CASE WHEN code = 'ti' THEN med END) as ti_med,
    MAX(CASE WHEN code = 'ti' THEN p95 END) as ti_95th,
    MAX(CASE WHEN code = 'te' THEN med END) as te_med,
    MAX(CASE WHEN code = 'te' THEN p95 END) as te_95th,
    MAX(CASE WHEN code = 'leak' THEN p95 END) as leak_95th,
    MAX(CASE WHEN code = 'flg' THEN p95 END) as fl_95th,
    MAX(CASE WHEN code = 'pulse' THEN med END) as pulse_med,
    MAX(CASE WHEN code = 'pulse' THEN p95 END) as pulse_95th,
    MAX(CASE WHEN code = 'spo2' THEN p05_read END) as spo2_5th,
    MAX(CASE WHEN code = 'spo2' THEN med END) as spo2_med,
    -- Time with actual SpO2 readings, so dropouts and time without the oximeter don't count
    MAX(CASE WHEN code = 'spo2' THEN seconds_read END) as oxi_seconds,
    MAX(CASE WHEN code = 'spo2' THEN seconds_below_90 END) as t90_seconds,
    MAX(CASE WHEN code = 'spo2' THEN seconds_below_94 END) as t94_seconds
  FROM percentiles
  GROUP BY oscar_date
),
-- Device settings, one row per session that has a therapy mode
session_config AS (
  SELECT
    d.oscar_date, d.id, d.start_time, d.duration,
    -- ResMed mode: 0 CPAP, 1 AutoSet, 3 Bilevel-S, 6 VPAPauto, 7 ASV, 8 ASVAuto,
    -- 11 AutoSet for Her.
    -- PAPMode is OSCAR's guess when the card has no settings record for the day.
    COALESCE(
      MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_mode' THEN st.value END),
      MAX(CASE WHEN LOWER(c.channel_code) = 'papmode'
               THEN CASE CAST(st.value AS INTEGER) WHEN 1 THEN 0 WHEN 2 THEN 1 WHEN 3 THEN 3 WHEN 4 THEN 6
                                              WHEN 6 THEN 7 WHEN 7 THEN 8 END END)
    ) as mode,
    MAX(CASE WHEN LOWER(c.channel_code) = 'pressure' THEN st.value END) as set_pressure,
    MAX(CASE WHEN LOWER(c.channel_code) = 'pressuremin' THEN st.value END) as min_pressure,
    MAX(CASE WHEN LOWER(c.channel_code) = 'pressuremax' THEN st.value END) as max_pressure,
    MAX(CASE WHEN LOWER(c.channel_code) = 'ipap' THEN st.value END) as ipap,
    MAX(CASE WHEN LOWER(c.channel_code) = 'ipaphi' THEN st.value END) as max_ipap,
    MAX(CASE WHEN LOWER(c.channel_code) = 'epap' THEN st.value END) as epap,
    MAX(CASE WHEN LOWER(c.channel_code) = 'epaplo' THEN st.value END) as min_epap,
    MAX(CASE WHEN LOWER(c.channel_code) = 'epaphi' THEN st.value END) as max_epap,
    MAX(CASE WHEN LOWER(c.channel_code) = 'ps' THEN st.value END) as ps,
    MAX(CASE WHEN LOWER(c.channel_code) = 'psmin' THEN st.value END) as min_ps,
    MAX(CASE WHEN LOWER(c.channel_code) = 'psmax' THEN st.value END) as max_ps,
    MAX(CASE WHEN LOWER(c.channel_code) = 'epr' THEN st.value END) as epr,
    MAX(CASE WHEN LOWER(c.channel_code) = 'eprlevel' THEN st.value END) as epr_level,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_mask' THEN st.value END) as mask,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_climatecontrol' THEN st.value END) as climate_control,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_tempenable' THEN st.value END) as temp_enable,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_temp' THEN st.value END) as temperature,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_humidstat' THEN st.value END) as humid_status,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rms9_humidlevel' THEN st.value END) as humid_level,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_timin' THEN st.value END) as ti_min,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_timax' THEN st.value END) as ti_max,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_trigger' THEN st.value END) as trigger_level,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_cycle' THEN st.value END) as cycle_level,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_comfort' THEN st.value END) as response,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_riseenable' THEN st.value END) as rise_enable,
    MAX(CASE WHEN LOWER(c.channel_code) = 'rmas1x_risetime' THEN st.value END) as rise_time
  FROM day_sessions d
  JOIN session_settings st ON st.session_id = d.id
  JOIN channels c ON c.channel_id = st.channel_id AND c.profile_id = st.profile_id
  GROUP BY d.oscar_date, d.id, d.start_time, d.duration
),
-- Report the settings of the day's longest CPAP session, preferring one with a known mode
config AS MATERIALIZED (
  SELECT * FROM (
    SELECT sc.*,
      -- EPR level in effect, 0 when EPR is off
      CASE WHEN epr > 0 THEN COALESCE(epr_level, 0) ELSE 0 END as epr_drop,
      ROW_NUMBER() OVER (PARTITION BY oscar_date ORDER BY mode = 16, duration DESC, start_time, id) as rn
    FROM session_config sc
    WHERE mode IS NOT NULL
  )
  WHERE rn = 1
),
nights AS (
  SELECT oscar_date, LEAD(oscar_date) OVER (ORDER BY oscar_date) as next_date
  FROM session_days
),
-- Nights with data, plus the empty nights in gaps of 7 or fewer (dates 8 or fewer days apart)
calendar AS (
  SELECT oscar_date as date, next_date FROM nights
  UNION ALL
  SELECT date(date, '+1 day'), next_date
  FROM calendar
  WHERE date(date, '+1 day') < next_date
    AND julianday(next_date) - julianday(date) <= 8
),
-- ASV modes only: share of time IPAP is within 0.5 of the highest value the PS maximum allows.
-- Exact for ASV (fixed EPAP), approximate for ASVAuto (uses the night's median EPAP).
ps_limit AS (
  SELECT h.oscar_date,
    100.0 * SUM(CASE WHEN h.value >= p.epap_med + cfg.max_ps - 0.5 THEN h.seconds ELSE 0 END)
      / NULLIF(SUM(h.seconds), 0) as at_max_pct
  FROM histogram h
  JOIN pct p ON p.oscar_date = h.oscar_date
  JOIN config cfg ON cfg.oscar_date = h.oscar_date
  WHERE h.code = 'pressure' AND cfg.mode IN (7, 8)
    AND p.epap_med IS NOT NULL AND cfg.max_ps IS NOT NULL
  GROUP BY h.oscar_date
)
SELECT
  cal.date as Date,
  ROUND(sd.mask_on_hours, 2) as CpapHrs,
  -- Settings
  CASE CAST(cfg.mode AS INTEGER)
    WHEN 0 THEN 'CPAP'
    WHEN 1 THEN 'AutoSet'
    WHEN 11 THEN 'AutoSet for Her'
    WHEN 3 THEN 'Bilevel-S'
    WHEN 6 THEN 'VPAPauto'
    WHEN 7 THEN 'ASV'
    WHEN 8 THEN 'ASVAuto'
    WHEN 16 THEN 'Unknown'  -- OSCAR found no usable settings for the night
    ELSE 'Unsupported (' || CAST(cfg.mode AS INTEGER) || ')'
  END as Mode,
  CASE WHEN cfg.mode <> 16 THEN CASE CAST(cfg.mask AS INTEGER)
    WHEN 0 THEN 'Pillows' WHEN 1 THEN 'Full Face' WHEN 2 THEN 'Nasal'
    ELSE CASE WHEN cfg.mask IS NOT NULL THEN 'Unknown' END
  END END as Mask,
  CASE CAST(cfg.climate_control AS INTEGER) WHEN 0 THEN 'Auto' WHEN 1 THEN 'Manual' END as Climate,
  CASE WHEN cfg.temp_enable >= 1 THEN cfg.temperature END as TempC,
  CASE WHEN cfg.humid_status >= 1 THEN cfg.humid_level END as Humidity,
  -- Pressure limits, calculated where the mode has no such setting:
  --   CPAP, AutoSet: EPAP = pressure - EPR, but never below 4 (the machine's own floor)
  --   Bilevel-S: fixed EPAP and IPAP, so minimum = maximum
  --   VPAPauto: IPAP minimum = min EPAP + PS, EPAP maximum = max IPAP - PS
  --   ASV: fixed EPAP; IPAP = EPAP + min/max PS
  --   ASVAuto: IPAP minimum = min EPAP + min PS, IPAP maximum = max EPAP + max PS
  ROUND(CASE
    WHEN cfg.mode = 0 THEN MAX(cfg.set_pressure - cfg.epr_drop, MIN(cfg.set_pressure, 4))
    WHEN cfg.mode IN (1, 11) THEN MAX(cfg.min_pressure - cfg.epr_drop, MIN(cfg.min_pressure, 4))
    WHEN cfg.mode IN (3, 7) THEN cfg.epap
    WHEN cfg.mode IN (6, 8) THEN cfg.min_epap
  END, 2) as SetEpapMin,
  ROUND(CASE
    WHEN cfg.mode = 0 THEN MAX(cfg.set_pressure - cfg.epr_drop, MIN(cfg.set_pressure, 4))
    WHEN cfg.mode IN (1, 11) THEN MAX(cfg.max_pressure - cfg.epr_drop, MIN(cfg.max_pressure, 4))
    WHEN cfg.mode IN (3, 7) THEN cfg.epap
    WHEN cfg.mode = 6 THEN cfg.max_ipap - cfg.ps
    WHEN cfg.mode = 8 THEN cfg.max_epap
  END, 2) as SetEpapMax,
  ROUND(CASE
    WHEN cfg.mode = 0 THEN cfg.set_pressure
    WHEN cfg.mode IN (1, 11) THEN cfg.min_pressure
    WHEN cfg.mode = 3 THEN cfg.ipap
    WHEN cfg.mode = 6 THEN cfg.min_epap + cfg.ps
    WHEN cfg.mode = 7 THEN cfg.epap + cfg.min_ps
    WHEN cfg.mode = 8 THEN cfg.min_epap + cfg.min_ps
  END, 2) as SetIpapMin,
  ROUND(CASE
    WHEN cfg.mode = 0 THEN cfg.set_pressure
    WHEN cfg.mode IN (1, 11) THEN cfg.max_pressure
    WHEN cfg.mode = 3 THEN cfg.ipap
    WHEN cfg.mode = 6 THEN cfg.max_ipap
    WHEN cfg.mode = 7 THEN cfg.epap + cfg.max_ps
    WHEN cfg.mode = 8 THEN cfg.max_epap + cfg.max_ps
  END, 2) as SetIpapMax,
  -- Pressure support. Minimum and maximum differ only in the ASV modes.
  ROUND(CASE
    -- AirSense modes: EPR level, 0 when EPR is off
    WHEN cfg.mode IN (0, 1, 11) THEN cfg.epr_drop
    -- Bilevel-S has no PS setting of its own
    WHEN cfg.mode = 3 THEN cfg.ipap - cfg.epap
    WHEN cfg.mode = 6 THEN cfg.ps
    WHEN cfg.mode IN (7, 8) THEN cfg.min_ps
  END, 2) as SetPsMin,
  ROUND(CASE
    -- AirSense modes: EPR level, 0 when EPR is off
    WHEN cfg.mode IN (0, 1, 11) THEN cfg.epr_drop
    -- Bilevel-S has no PS setting of its own
    WHEN cfg.mode = 3 THEN cfg.ipap - cfg.epap
    WHEN cfg.mode = 6 THEN cfg.ps
    WHEN cfg.mode IN (7, 8) THEN cfg.max_ps
  END, 2) as SetPsMax,
  ROUND(cfg.ti_min, 2) as SetTiMin,
  ROUND(cfg.ti_max, 2) as SetTiMax,
  CASE CAST(cfg.trigger_level AS INTEGER)
    WHEN 0 THEN 'Very Low' WHEN 1 THEN 'Low' WHEN 2 THEN 'Med' WHEN 3 THEN 'High' WHEN 4 THEN 'Very High'
  END as "Trigger",
  CASE CAST(cfg.cycle_level AS INTEGER)
    WHEN 0 THEN 'Very Low' WHEN 1 THEN 'Low' WHEN 2 THEN 'Med' WHEN 3 THEN 'High' WHEN 4 THEN 'Very High'
  END as "Cycle",
  CASE CAST(cfg.response AS INTEGER) WHEN 0 THEN 'Standard' WHEN 1 THEN 'Soft' END as Response,
  CASE WHEN cfg.rise_enable >= 1 THEN cfg.rise_time END as RiseTimeMs,
  -- Event counts (null when the day has no CPAP session). On summary-only nights OA, UA, H and CA
  -- are OSCAR's estimates from the machine's nightly indexes; RERA and user flags are not available.
  CASE WHEN sd.mask_on_hours > 0 THEN COALESCE(d.oa_count, 0) END as ObstructiveCnt,
  CASE WHEN sd.mask_on_hours > 0 THEN COALESCE(d.ua_count, 0) END as UnclassifiedCnt,
  CASE WHEN sd.mask_on_hours > 0 THEN COALESCE(d.h_count, 0) END as HypopneaCnt,
  CASE WHEN sd.mask_on_hours > 0 THEN COALESCE(d.ca_count, 0) END as ClearAirwayCnt,
  CASE WHEN d.has_detail = 1 THEN d.rera_count END as ReraCnt,
  CASE WHEN d.has_detail = 1 THEN d.uf1_count END as UserFlag1Cnt,
  CASE WHEN d.has_detail = 1 THEN d.uf2_count END as UserFlag2Cnt,
  -- Null when apneas were counted but no durations exist (summary-only data)
  CASE WHEN sd.mask_on_hours > 0
        AND NOT (d.apnea_seconds = 0 AND d.oa_count + d.ua_count + d.ca_count > 0)
       THEN ROUND(d.apnea_seconds, 0) END as ApneaSec,
  -- Cheyne-Stokes breathing flagged by the machine. 0 can also mean the machine doesn't flag it.
  CASE WHEN d.has_detail = 1 THEN ROUND(d.csr_seconds, 0) END as CsrSec,
  -- Null when Steady Breathing is not enabled in OSCAR
  ROUND(100.0 * d.steady_seconds / NULLIF(d.steady_total_seconds, 0), 2) as SteadyPct,
  -- Pressure / IPAP
  ROUND(d.pressure_min, 2) as IpapMin,
  ROUND(p.pressure_med, 2) as IpapMed,
  ROUND(d.pressure_avg, 2) as IpapAvg,
  ROUND(p.pressure_95th, 2) as IpapP95,
  -- EPAP
  ROUND(d.epap_min, 2) as EpapMin,
  ROUND(p.epap_med, 2) as EpapMed,
  ROUND(d.epap_avg, 2) as EpapAvg,
  ROUND(p.epap_95th, 2) as EpapP95,
  -- Delivered pressure support, from the IPAP and EPAP percentiles. PLACEHOLDER: approximate in
  -- ASVAuto, and not yet checked that the machine records real IPAP changes in the ASV modes.
  ROUND(p.pressure_med - p.epap_med, 2) as PsMed,
  ROUND(p.pressure_95th - p.epap_95th, 2) as PsP95,
  ROUND(pl.at_max_pct, 2) as PsMaxPct,
  -- Minute ventilation (L/min)
  ROUND(p.mv_5th, 2) as MinuteVentP05,
  ROUND(p.mv_med, 2) as MinuteVentMed,
  ROUND(p.mv_95th, 2) as MinuteVentP95,
  ROUND(p.mv_995th, 2) as MinuteVentP995,
  -- Target ventilation. Null unless the machine records it; it records 0 in modes without a target.
  ROUND(NULLIF(p.target_mv_med, 0), 2) as TargetVentMed,
  -- Tidal volume (mL)
  ROUND(p.tv_5th, 1) as TidalVolP05,
  ROUND(p.tv_med, 1) as TidalVolMed,
  ROUND(p.tv_95th, 1) as TidalVolP95,
  ROUND(p.tv_995th, 1) as TidalVolP995,
  -- Respiratory rate (breaths/min)
  ROUND(p.rr_5th, 2) as RespRateP05,
  ROUND(p.rr_med, 2) as RespRateMed,
  ROUND(p.rr_95th, 2) as RespRateP95,
  -- Spontaneous cycle and trigger (bilevel machines only)
  ROUND(d.spontcyc_min, 2) as SpontCycleMin,
  ROUND(p.spontcyc_med, 2) as SpontCycleMed,
  ROUND(d.spontcyc_avg, 2) as SpontCycleAvg,
  ROUND(d.sponttrig_min, 2) as SpontTriggerMin,
  ROUND(p.sponttrig_med, 2) as SpontTriggerMed,
  ROUND(d.sponttrig_avg, 2) as SpontTriggerAvg,
  -- Inspiratory and expiratory time (seconds)
  ROUND(p.ti_med, 2) as InspTimeMed,
  ROUND(p.ti_95th, 2) as InspTimeP95,
  ROUND(p.te_med, 2) as ExpTimeMed,
  ROUND(p.te_95th, 2) as ExpTimeP95,
  -- Snore (0.0 to 5.0 scale)
  ROUND(d.snore_avg, 3) as SnoreAvg,
  -- Leak rate (L/min)
  ROUND(d.leak_avg, 3) as LeakAvg,
  ROUND(p.leak_95th, 2) as LeakP95,
  -- Flow limitation (0.00 to 1.00 scale)
  ROUND(d.fl_avg, 3) as FlowLimitAvg,
  ROUND(p.fl_95th, 2) as FlowLimitP95,
  -- Oximetry during CPAP (null when no session >= 30m has SpO2 readings during a counted CPAP session)
  CASE WHEN p.oxi_seconds > 0 THEN ROUND(p.oxi_seconds / 3600.0, 2) END as OxiHrs,
  oe.pc_count as PulseChangeCnt,
  oe.sd_count as SpO2DropCnt,
  CAST(ROUND(p.t90_seconds) AS INTEGER) as T90Sec,
  CAST(ROUND(p.t94_seconds) AS INTEGER) as T94Sec,
  ROUND(os.spo2_min, 1) as SpO2Min,
  ROUND(p.spo2_5th, 1) as SpO2P05,
  ROUND(p.spo2_med, 1) as SpO2Med,
  ROUND(os.spo2_avg, 2) as SpO2Avg,
  ROUND(os.pulse_min, 1) as PulseMin,
  ROUND(p.pulse_med, 1) as PulseMed,
  ROUND(p.pulse_95th, 1) as PulseP95,
  COALESCE(sd.cpap_sessions, 0) as CpapSessions,
  -- Sessions with SpO2 data during CPAP
  COALESCE(od.oxi_sessions, 0) as OxiSessions
FROM calendar cal
LEFT JOIN session_days sd ON sd.oscar_date = cal.date
LEFT JOIN daily d ON d.oscar_date = cal.date
LEFT JOIN oxi_days od ON od.oscar_date = cal.date
LEFT JOIN oxi_stats os ON os.oscar_date = cal.date
LEFT JOIN oxi_events oe ON oe.oscar_date = cal.date
LEFT JOIN pct p ON p.oscar_date = cal.date
LEFT JOIN config cfg ON cfg.oscar_date = cal.date
LEFT JOIN ps_limit pl ON pl.oscar_date = cal.date
ORDER BY cal.date
