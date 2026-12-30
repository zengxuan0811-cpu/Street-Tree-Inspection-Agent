"""Prepare a route map from the actual receipts for one dispatch plan."""

from dispatch import RECENT_STATES
from paperwork import route_for, visit_time


CREW_COLORS = ("#075c59", "#2a52a1", "#5a3c91", "#9b481a", "#1d718c")
STATUS_TONE = {"正常": "done", "发现隐患": "hazard", "需要复查": "review"}
STATUS_ORDER = {"正常": 0, "需要复查": 1, "发现隐患": 2}


def station_receipts(ledger_rows, session_rows, phone_rows):
    """Keep the latest finding per tree and the most significant current finding per stop."""
    latest = {}
    for station in (*ledger_rows, *phone_rows, *session_rows):
        key = station["road_id"], station.get("tree_id", "")
        if key not in latest or station["time"] > latest[key]["time"]:
            latest[key] = station
    chosen = {}
    for (road_id, _), station in latest.items():
        status = station["status"]
        order = STATUS_ORDER.get(status, -1), station["time"]
        if road_id not in chosen or order > chosen[road_id][0]:
            chosen[road_id] = order, station
    return {road_id: station for road_id, (_, station) in chosen.items()}


def map_progress(plan, receipts):
    routes, stops, summaries = [], [], []
    if not plan:
        return routes, stops, summaries
    for group, crew in enumerate(plan["crews"], 1):
        if not crew["stops"]:
            continue
        color = CREW_COLORS[(group - 1) % len(CREW_COLORS)]
        routes.append({"points": route_for(crew, plan["return_to_base"]), "color": color, "label": crew["name"]})
        counts = dict.fromkeys(RECENT_STATES, 0)
        for index, stop in enumerate(crew["stops"], 1):
            road = stop["road"]
            report = receipts.get(stop["id"]) or {}
            state = report.get("status")
            if state in counts:
                counts[state] += 1
            eta = visit_time(plan, stop["arrival"])
            label = f"{crew['name']} · 第 {index} 站 · {road['map_name']}"
            details = f"预计到达 {eta}"
            if state:
                received = report["time"][11:16]
                details += f" · {state} · {received} 回执"
                photos = report.get("photo_count") or len(report.get("photos", ()))
                if photos:
                    details += f" · {photos} 张照片"
            stops.append({"lat": road["lat"], "lng": road["lng"], "geometry": road.get("geometry"),
                          "badge": f"{group}-{index}", "tone": STATUS_TONE.get(state, "pending"),
                          "label": label, "details": details})
        summaries.append({"crew": crew["name"], "color": color, "stops": len(crew["stops"]),
                          "reported": sum(counts.values()), "hazards": counts["发现隐患"], "review": counts["需要复查"]})
    return routes, stops, summaries
