"""Threshold-driven weather coverage and alert timing for the watchboard."""

from datetime import timedelta

from dispatch import match_forecasts
from forecast import forecast_samples


def monitor_snapshot(roads, raw, points, now, fetched, hours, trigger):
    cells = forecast_samples(raw, points, now, hours, trigger)
    for i, cell in enumerate(cells, 1):
        cell["id"] = str(i)
    matches = match_forecasts(roads, cells) if cells else {}
    affected = {key for key, cell in matches.items() if not cell["missing_hours"] and cell["first_wind"]}
    missing = len(roads) - len(matches) + sum(bool(cell["missing_hours"]) for cell in matches.values())
    visible = [cell for cell in cells if cell.get("road_count")]
    onset = min((cell["first_wind"] for key, cell in matches.items() if key in affected), default=None)
    # An observed threshold in a gap-bearing grid may be earlier than the reported coverage.
    precaution = min((cell["first_wind"] for cell in visible if cell["first_wind"]), default=None)
    peak = max((cell["gust"] for cell in visible if cell["gust"] is not None), default=None)
    lead = (onset - now).total_seconds() / 60 if onset else None
    if peak is None:
        stage = "unavailable"
    elif lead is None:
        stage = "partial" if precaution or missing == len(roads) else "clear"
    elif lead <= 0:
        stage = "current"
    else:
        stage = "alert" if lead <= 60 else "later"
    key = f"{trigger:.2f}/{onset.isoformat()}/{stage}" if stage in {"alert", "current"} else None
    return {"cells": visible, "matches": matches, "affected": affected, "missing": missing,
            "first_wind": precaution, "expected": onset, "peak": peak, "at": now, "checked": fetched,
            "stage": stage, "key": key, "lead": lead, "hours": hours, "trigger": trigger}


def map_overview(snapshot, roads):
    cells = [{"lat": cell["lat"], "lng": cell["lng"],
              "tone": "missing" if cell["missing_hours"] else "active" if cell["first_wind"] else "quiet",
              "label": f"{cell.get('sample_road', '预报格点')}附近 · " + (
                  f"预报缺测 · {cell['missing_hours']} 小时" if cell["missing_hours"] else
                  f"峰值阵风 {cell['gust']:.1f} m/s · {cell['road_count']:,} 个关联路段")}
             for cell in snapshot["cells"]]
    # Merge connected shapes into one lightweight overlay. The counts above use every matched road.
    lines = []
    for key in sorted(snapshot["affected"]):
        geometry = roads[key].get("geometry") or {}
        if geometry.get("type") == "LineString":
            lines.append(geometry["coordinates"])
        elif geometry.get("type") == "MultiLineString":
            lines.extend(geometry["coordinates"])
    return cells, {"type": "MultiLineString", "coordinates": lines}


def imminent_example(points, now, hours):
    """A deterministic exercise with its first threshold hour about an hour ahead."""
    current = now.replace(minute=0, second=0, microsecond=0)
    ends = [(current + timedelta(hours=i)).isoformat(timespec="minutes") for i in range(hours + 2)]
    return [{"latitude": lat, "longitude": lng, "hourly": {"time": ends,
             "wind_gusts_10m": [16.5 if lng >= 116.27 and 2 <= i < 7 else 7
                                for i in range(len(ends))]}} for lat, lng in points]
