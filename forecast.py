"""Read an hourly wind forecast for the selected part of Fengtai."""

from datetime import datetime, timedelta
from math import cos, isfinite, radians

import requests


API = "https://api.open-meteo.com/v1/forecast"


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


def get_hourly(points, hours):
    response = requests.get(API, params={
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in points),
        "longitude": ",".join(f"{lng:.4f}" for _, lng in points),
        "hourly": "wind_gusts_10m", "wind_speed_unit": "ms", "timezone": "Asia/Shanghai",
        "forecast_hours": hours + 2,
    }, timeout=12)
    response.raise_for_status()
    records = response.json()
    batch = records if isinstance(records, list) else [records]
    if len(batch) != len(points):
        raise ValueError("采样点与预报返回的数量不一致。")
    return batch


def forecast_samples(raw, points, now, hours, trigger):
    """Read the hour-ending values whose intervals overlap the requested horizon."""
    hour = timedelta(hours=1)
    expected = [now.replace(minute=0, second=0, microsecond=0) + i * hour
                for i in range(1, hours + (2 if now.minute else 1))]
    expected_times = set(expected)
    grouped = {}
    for record, (latitude, longitude) in zip(raw, points):
        cell_lat, cell_lng = record.get("latitude"), record.get("longitude")
        cell = round(cell_lat if cell_lat is not None else latitude, 5), round(cell_lng if cell_lng is not None else longitude, 5)
        values = grouped.setdefault(cell, {})
        hourly = record.get("hourly") or {}
        for end, gust in zip(hourly.get("time", []), hourly.get("wind_gusts_10m", [])):
            if isinstance(gust, (int, float)) and isfinite(gust) and gust >= 0:
                time = datetime.fromisoformat(end)
                if time in expected_times:
                    values[time] = max(values.get(time, 0), gust)

    samples = []
    for (latitude, longitude), values in grouped.items():
        intervals = [(time, values[time]) for time in expected if time in values]
        active = [end - hour for end, gust in intervals if gust >= trigger]
        peak_end, peak = max(intervals, key=lambda item: item[1], default=(None, None))
        samples.append({"lat": latitude, "lng": longitude, "gust": peak, "peak_end": peak_end,
                        "first_wind": min(active, default=None), "hit_hours": len(active),
                        "missing_hours": len(expected) - len(intervals), "intervals": intervals})
    return samples
