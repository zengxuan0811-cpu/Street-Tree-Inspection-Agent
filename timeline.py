"""Forecast intervals and crew milestones for the time slider."""

from datetime import timedelta


HOUR = timedelta(hours=1)


def demo_weather(points, start, hours):
    """Fixed shapes for a labelled exercise, independent of the network forecast."""
    hour = start.replace(minute=0, second=0, microsecond=0)
    times = [(hour + i * HOUR).isoformat(timespec="minutes") for i in range(hours + 2)]
    out = []
    for lat, lng in points:
        first_hour = 5 if lng >= 116.27 else 7
        gusts = [round(8 + min(3.5, i) if i < first_hour else max(8, 18.5 - abs(first_hour + 2 - i) * 1.5), 1)
                 for i in range(len(times))]
        out.append({"latitude": lat, "longitude": lng, "hourly": {"time": times, "wind_gusts_10m": gusts}})
    return out


def forecast_at(cells, moment, trigger):
    points = []
    for cell in cells:
        gust = next((gust for end, gust in cell["intervals"] if end - HOUR <= moment < end), None)
        tone = "missing" if gust is None else "active" if gust >= trigger else "quiet"
        detail = "该小时缺测" if gust is None else f"阵风 {gust:.1f} m/s"
        points.append({"lat": cell["lat"], "lng": cell["lng"], "tone": tone,
                       "label": f"{cell.get('sample_road', '网格预报')}附近 · {detail}"})
    return points


def crew_at(crew, minutes):
    stops = crew["stops"]
    completed = sum(stop["finish"] <= minutes for stop in stops)
    current = next((stop for stop in stops if stop["finish"] > minutes), None)
    if not stops:
        status = "暂无任务"
    elif current:
        prefix = "预计巡检" if current["arrival"] <= minutes else "预计前往"
        status = f"{prefix} {current['road']['map_name']}"
    elif minutes < crew["used"] + crew["return_minutes"]:
        status = "预计返程中"
    else:
        status = "预计结束"
    return completed, status
