"""Read gust planning intervals and a separate quarter-hour trend for Fengtai."""

from datetime import datetime, timedelta
from math import cos, isfinite, radians

import requests


API = "https://api.open-meteo.com/v1/forecast"
MONITOR_HOURS = 24
TREND_MINUTES = 15
HOUR = timedelta(hours=1)
QUARTER_HOUR = timedelta(minutes=TREND_MINUTES)


def pre_wind_window(first_wind, at):
    """Return remaining pre-wind minutes and whether the wind interval has started.

    The forecast is hourly.  When the current hour already reaches the trigger,
    its interval started at the top of the hour and the pre-wind window is over.
    The caller must then switch to emergency allocation instead of capping every
    crew's usable minutes at zero.
    """
    if first_wind is None:
        return None, False
    started = first_wind <= at
    minutes = max(0, int((first_wind - at).total_seconds() // 60))
    return minutes, started


def forecast_points(roads):
    cells = {}
    for road in roads.values():
        latitude, longitude = road["lat"], road["lng"]
        row, column = round(latitude / 0.075), round(longitude / 0.095)
        dist = (latitude - row * 0.075) ** 2 + ((longitude - column * 0.095) * cos(radians(latitude))) ** 2
        index = row, column
        candidate = dist, latitude, longitude
        if index not in cells or candidate < cells[index]:
            cells[index] = candidate
    return tuple(cells[key][1:] for key in sorted(cells))


def _request_gusts(points, hours, trend):
    params = {
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in points),
        "longitude": ",".join(f"{lng:.4f}" for _, lng in points),
        "hourly": "wind_gusts_10m", "wind_speed_unit": "ms", "timezone": "Asia/Shanghai",
        "forecast_hours": hours + 2,
    }
    if trend:
        params.update(minutely_15="wind_gusts_10m", past_minutely_15=1,
                      forecast_minutely_15=(hours + 2) * 4)
    response = requests.get(API, params=params, timeout=9)
    response.raise_for_status()
    records = response.json()
    batch = records if isinstance(records, list) else [records]
    if len(batch) != len(points) or not all(isinstance(record, dict) for record in batch):
        raise ValueError("采样点与预报返回的数量不一致。")
    return batch


def get_hourly(points, hours):
    return _request_gusts(points, hours, False)


def get_gust_forecast(points, hours=MONITOR_HOURS):
    try:
        return _request_gusts(points, hours, True)
    except requests.HTTPError as error:
        if error.response is None or error.response.status_code not in (400, 422):
            raise
    return get_hourly(points, hours)


def interval_ends(now, hours, step):
    minute = int(step.total_seconds() // 60)
    floor = now.replace(minute=now.minute // minute * minute, second=0, microsecond=0)
    horizon = now + timedelta(hours=hours)
    count = -(-(horizon - floor) // step)
    return [floor + index * step for index in range(1, count + 1)]


def merge_values(bucket, record, field, expected):
    series = record.get(field) or {}
    for stamp, gust in zip(series.get("time", []), series.get("wind_gusts_10m", [])):
        if not isinstance(gust, (int, float)) or not isfinite(gust) or gust < 0:
            continue
        try:
            end = datetime.fromisoformat(stamp)
        except (ValueError, TypeError):
            continue
        if end in expected:
            bucket[end] = max(bucket.get(end, 0), gust)


def forecast_samples(raw, points, now, hours, trigger):
    """Only the underlying hourly maximum can set the operational wind window."""
    expected = interval_ends(now, hours, HOUR)
    expected_trend = interval_ends(now, hours, QUARTER_HOUR)
    hour_set, trend_set = set(expected), set(expected_trend)
    grouped = {}
    for record, (latitude, longitude) in zip(raw, points):
        cell_lat, cell_lng = record.get("latitude"), record.get("longitude")
        cell = round(cell_lat if cell_lat is not None else latitude, 5), round(cell_lng if cell_lng is not None else longitude, 5)
        hourly, trend = grouped.setdefault(cell, ({}, {}))
        merge_values(hourly, record, "hourly", hour_set)
        merge_values(trend, record, "minutely_15", trend_set)

    samples = []
    for (latitude, longitude), (values, trend) in grouped.items():
        intervals = [(time, values[time]) for time in expected if time in values]
        active = [end - HOUR for end, gust in intervals if gust >= trigger]
        peak_end, peak = max(intervals, key=lambda item: item[1], default=(None, None))
        samples.append({"lat": latitude, "lng": longitude, "gust": peak, "peak_end": peak_end,
                        "first_wind": min(active, default=None), "hit_hours": len(active),
                        "missing_hours": len(expected) - len(intervals), "intervals": intervals,
                        "trend": [(time, trend[time]) for time in expected_trend if time in trend]})
    return samples
