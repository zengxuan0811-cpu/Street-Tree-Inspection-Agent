"""Read an hourly wind forecast for the selected part of Fengtai."""

from datetime import datetime, timedelta

import requests


API = "https://api.open-meteo.com/v1/forecast"


def forecast_points(roads):
    cells = {}
    for road in roads.values():
        latitude, longitude = road["lat"], road["lng"]
        index = round(latitude / 0.075), round(longitude / 0.095)
        cells.setdefault(index, (latitude, longitude))
    return tuple(cells[key] for key in sorted(cells))


def get_hourly(points, hours):
    response = requests.get(API, params={
        "latitude": ",".join(f"{lat:.4f}" for lat, _ in points),
        "longitude": ",".join(f"{lng:.4f}" for _, lng in points),
        "hourly": "wind_gusts_10m", "wind_speed_unit": "ms", "timezone": "Asia/Shanghai",
        "forecast_hours": hours + 1,
    }, timeout=12)
    response.raise_for_status()
    records = response.json()
    batch = records if isinstance(records, list) else [records]
    if len(batch) != len(points):
        raise ValueError("采样点与预报返回的数量不一致。")
    return batch


def forecast_summary(raw, points, now, trigger):
    samples, first_hits = [], []
    for sample, (lat, lng) in zip(raw, points):
        hourly = sample["hourly"]
        values = [(datetime.fromisoformat(time), float(gust)) for time, gust in
                  zip(hourly["time"], hourly["wind_gusts_10m"]) if gust is not None]
        values = [(time, gust) for time, gust in values if time > now]
        if not values:
            continue
        # Wind gusts are maxima for the hour ending at the reported timestamp.
        active = [max(time - timedelta(hours=1), now) for time, gust in values if gust >= trigger]
        if active:
            first_hits.append(min(active))
        samples.append({"lat": lat, "lng": lng, "gust": max(value for _, value in values)})
    return samples, min(first_hits) if first_hits else None
