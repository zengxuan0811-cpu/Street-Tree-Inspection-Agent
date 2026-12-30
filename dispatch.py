"""Evidence screening and crew allocation for the Fengtai dispatch board."""

import re
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from math import asin, ceil, cos, log1p, radians, sin, sqrt

from inspection_checks import check_at


FILING_ID = re.compile(r"FT\d{4}-\d{3}\b", re.IGNORECASE)
RECENT_STATES = ("正常", "发现隐患", "需要复查")
FACILITIES = (("school", "学校", 200, 8), ("hospital", "医院", 200, 8), ("bus", "公交站", 100, 5))
WIND_LEVELS = {"蓝色": 4, "黄色": 8, "橙色": 12, "红色": 16}


def distance(lat1, lng1, lat2, lng2):
    a, b = radians(lat1), radians(lat2)
    value = sin((b - a) / 2) ** 2 + cos(a) * cos(b) * sin(radians(lng2 - lng1) / 2) ** 2
    return 12742 * asin(min(1, sqrt(value)))


def number(value, default=0):
    return float(value) if value not in (None, "") else default


def point_in_scope(segment, center, radius):
    """Use distance to the mapped segment, including roads crossing the perimeter."""
    lat, lng = center["lat"], center["lng"]
    geometry = segment["geometry"]
    lines = geometry["coordinates"] if geometry["type"] == "MultiLineString" else [geometry["coordinates"]]
    sx = 111.2 * cos(radians(lat))
    closest = None
    for line in lines:
        for (x1, y1), (x2, y2) in zip(line, line[1:]):
            if min(y1, y2) > lat + radius / 111.2 or max(y1, y2) < lat - radius / 111.2:
                continue
            if min(x1, x2) > lng + radius / sx or max(x1, x2) < lng - radius / sx:
                continue
            ax, ay = (x1 - lng) * sx, (y1 - lat) * 111.2
            dx, dy = (x2 - x1) * sx, (y2 - y1) * 111.2
            square = dx * dx + dy * dy
            t = max(0, min(1, -(ax * dx + ay * dy) / square)) if square else 0
            point_distance = (ax + t * dx) ** 2 + (ay + t * dy) ** 2
            if point_distance <= radius * radius and (closest is None or point_distance < closest[0]):
                closest = (point_distance, y1 + t * (y2 - y1), x1 + t * (x2 - x1))
    return closest[1:] if closest else None


def scoped_roads(segments, center=None, radius=0, cutoff=None, historical=False):
    roads = {}
    for road_id, segment in segments.items():
        if segment["jurisdiction"] == "区外参照" or segment["lat"] is None or segment["lng"] is None:
            continue
        if historical and (not segment["latest_version"] or segment["latest_version"] >= cutoff.isoformat()):
            continue
        coordinate = point_in_scope(segment, center, radius) if center else (segment["lat"], segment["lng"])
        if not coordinate:
            continue
        lat, lng = segment["lat"], segment["lng"]
        if center and distance(center["lat"], center["lng"], lat, lng) > radius:
            lat, lng = coordinate
        roads[road_id] = {**segment, "lat": lat, "lng": lng}
    return roads


def historical_evidence(roads, filings, cutoff):
    """Estimate a smoothed reporting density by road class from dated cases and OSM length."""
    before = cutoff.isoformat()
    observed = {}
    lengths = Counter()
    links = defaultdict(set)
    for road_id, road in roads.items():
        refs = set(FILING_ID.findall(" ".join(str(road.get(key) or "") for key in ("broken_2023", "broken_2024"))))
        observed[road_id] = sorted(
            ref for ref in refs if filings.get(ref, {}).get("published_at") and filings[ref]["published_at"] <= before
        )
        kind = road["road_class"] or "其他"
        lengths[kind] += max(25, number(road["length_m"])) / 1000
        for ref in observed[road_id]:
            links[ref].add(road_id)
    linked_cases = Counter()
    for road_ids in links.values():
        for road_id in road_ids:
            linked_cases[roads[road_id]["road_class"] or "其他"] += 1 / len(road_ids)
    baseline = len(links) / max(sum(lengths.values()), 1)
    density = {kind: (linked_cases[kind] + 30 * baseline) / (km + 30) for kind, km in lengths.items()}
    return observed, density, len(links)


def match_forecasts(roads, samples):
    matches = {}
    for road_id, road in roads.items():
        cell = min(samples, key=lambda item: distance(road["lat"], road["lng"], item["lat"], item["lng"]))
        matches[road_id] = cell
        cell["road_count"] = cell.get("road_count", 0) + 1
        cell.setdefault("sample_road", road["name"] or road["map_name"])
    return matches


def score_road(road_id, road, refs, filings, tree, field, gust, level, density):
    checks, evidence = [], []
    sources = defaultdict(list)

    def add_evidence(source, detail, use):
        evidence.append(detail)
        sources[source].append((detail, use))

    score = 0
    focus = []
    if refs:
        records = [filings[ref] for ref in refs]
        issues = "、".join(dict.fromkeys(str(record.get("issue") or "异常") for record in records))
        add_evidence("历史工单", f"历史倒折候选 {len(refs)} 条 · {issues} · {'、'.join(refs)}",
                     "按原工单位置核对相关部位，并记录这次实际看到的异常。")
        recent = max(records, key=lambda record: str(record.get("published_at") or ""))
        place = str(recent.get("location") or "").strip()[:50]
        location = f"在{place}的本路段范围内，" if place else "在本段历史处置点附近，"
        check, parts = check_at(location, issues, "定位原记录位置，核对现存树木的异常并拍照。")
        checks.append(check)
        if parts:
            focus.append(parts)
        score += 21 + 9 * log1p(len(refs))
    if field and field["status"] in RECENT_STATES[1:]:
        trees = field.get("tree_ids", [])
        source = field.get("source", "现场回执")
        detail = f"{'树号 ' + '、'.join(trees[:5]) + ' · ' if trees else ''}{field['status']} · {field['time'][:16].replace('T', ' ')}"
        add_evidence("历史巡检" if source == "导入台账" else "现场回执", detail,
                     "逐株核对有树号的未闭合问题，或复查上次登记地点。")
        entries = field.get("tree_checks") or [{"note": field.get("note", "")}]
        field_checks, field_focus = [], []
        for item in entries:
            tree_id, location = item.get("tree_id"), item.get("location")
            label = f"树号 {tree_id}" if tree_id else "上次登记点"
            address = f"{label}（{location[:45]}）" if location else label
            note = str(item.get("note") or "").strip()
            check, parts = check_at(f"{address}，", note, "对照原记录复查并补充部位照片。")
            if note:
                check += f" 上次记录为「{note[:95]}」。"
            field_checks.append(check)
            if parts:
                field_focus.append(f"{label} · {parts}")
        checks = field_checks + checks
        focus = field_focus + focus
        score += 30 if field["status"] == "发现隐患" else 20
    tree_count = number(road.get("tree_points")) or number(tree.get("树库树点数"))
    tall = number(tree.get("树高均值_m")) >= 15 or number(tree.get("大树占比")) >= 0.3
    if tree_count:
        add_evidence("街景树点", f"街景候选树点 {int(tree_count)} 处" + (" · 高大树线索" if tall else ""),
                     "定位候选树木，现场核实树位与树冠状况。")
        if tall:
            checks.append("在高大树候选区段核对实树，重点观察偏冠、主枝连接点和树冠下方通行空间。")
        else:
            checks.append("沿街核对候选树点，记录可见树干损伤、枯枝与树池异常。")
        score += min(9, 3 * log1p(tree_count)) + (5 if tall else 0)
    for key, label, buffer, points in FACILITIES:
        metres = number(road.get(f"{key}_m"), float("inf"))
        if metres <= buffer:
            name = road.get(key) or label
            target = {"school": "校门与接送等候区", "hospital": "门急诊出入口和救护车通道", "bus": "候车区、站亭和上下车点"}[key]
            add_evidence("周边设施", f"{label} {name} · 约 {round(metres)} m", f"重点查看{target}一侧。")
            checks.append(f"重点查看{name}一侧，记录伸向{target}的枯枝、裂枝或倒伏影响范围。")
            if not focus:
                focus.append(f"{label}出入口周边")
            score += points
    road_kind = road["road_class"] or "其他"
    if str(road.get("sidewalk") or "").startswith(("是", "有")) or number(road.get("sidewalk_m"), float("inf")) <= 25:
        add_evidence("周边设施", "邻近人行道", "查看可能占用人行空间的部位。")
        checks.append("沿人行道侧观察悬枝、低枝和根盘隆起，标明可能占用的人行空间。")
        score += 4
    if road_kind in ("trunk", "primary", "secondary"):
        add_evidence("周边设施", "主干通行道路", "记录可能受影响的车道和路侧。")
        checks.append("从可安全到达的一侧观察伸入车道的枝条，记录受影响车道和路侧位置。")
        score += 4
    if gust is not None:
        add_evidence("气象预报", f"预报阵风 {gust:.1f} m/s", "结合本轮大风时段安排复查。")
        score += min(25, gust * 0.65 + max(gust - 10, 0) * (0.25 + min(score, 50) / 120))
    score += WIND_LEVELS.get(level, 0)
    score += min(7, 5 * density.get(road_kind, 0))
    if not checks:
        checks.append("确认该段是否有行道树，沿可通行侧检查树干、树冠和根盘，登记可见异常。")
    minutes = min(45, ceil(7 + number(road.get("length_m")) / 145 + min(tree_count, 30) / 6 + len(checks) * 2))
    return {"id": road_id, "road": road, "score": round(min(score, 100), 1), "checks": checks,
            "focus": "；".join(dict.fromkeys(focus[:2])) or ("历史点位复查" if refs else "现状巡查"),
            "evidence": evidence, "sources": dict(sources), "filings": refs, "inspection": minutes, "gust": gust}


def rank_roads(roads, observed, density, filings, tree_features, feedback, weather, provided=None, profiles=None):
    ranked = []
    for road_id in (provided if provided is not None else roads):
        if road_id not in roads:
            continue
        road = roads[road_id]
        profile = profiles[road_id] if profiles is not None else None
        if profile is not None and (profile["missing_hours"] or not profile["first_wind"]):
            continue
        gust = profile["gust"] if profile is not None else weather.get("max_gust_mps")
        task = score_road(road_id, road, observed.get(road_id, []), filings, tree_features.get(road_id, {}),
                          feedback.get(road_id), gust, weather["level"], density)
        if profile is not None:
            first = profile["first_wind"]
            lead = max(0, (first - weather["evaluated_at"]).total_seconds() / 3600)
            urgency = max(0, 6 - lead) + min(4, (profile["hit_hours"] - 1) * 1.25)
            task["score"] = round(min(100, task["score"] + urgency), 1)
            peak_start = profile["peak_end"] - timedelta(hours=1)
            detail = (f"预计 {first:%m-%d %H:%M} 起有达标时段 · 共 {profile['hit_hours']} 个小时区间"
                      f" · 峰值小时 {peak_start:%m-%d %H:%M}–{profile['peak_end']:%H:%M}")
            task["evidence"].append(detail)
            task["sources"]["气象预报"].append((detail, "达标更早、持续时间更长的路段提高巡检优先级。"))
            task["first_wind"] = first
        if provided is not None:
            task["score"] = provided[road_id]["优先分"]
            task["level"] = str(provided[road_id]["优先级"] or "未分档").strip() or "未分档"
        else:
            score = task["score"]
            task["level"] = "优先" if score >= 50 else "较高" if score >= 30 else "常规"
        ranked.append(task)
    return sorted(ranked, key=lambda task: (-task["score"], task.get("first_wind", datetime.max), task["id"]))


def planned_leg(start, end, speed):
    # Planning approximation for city blocks. The crew checks actual traffic and access before leaving.
    km = distance(*start, *end) * 1.45
    return km, ceil(60 * km / speed)


def allocate(ranked, teams, maximum, weather_window, return_to_base):
    crews = []
    for team in teams:
        budget = min(team["minutes"], weather_window) if weather_window is not None else team["minutes"]
        point = team["start"]["lat"], team["start"]["lng"]
        crews.append({**team, "budget": budget, "used": 0, "return_minutes": 0, "km": 0.0,
                      "return_km": 0.0, "point": point, "base": point, "stops": []})
    unassigned = []
    assigned = 0
    for task in ranked:
        if assigned == maximum:
            unassigned.append({**task, "reason": "达到本批路段数上限"})
            continue
        end = task["road"]["lat"], task["road"]["lng"]
        choices = []
        for i, crew in enumerate(crews):
            km, travel = planned_leg(crew["point"], end, crew["speed"])
            back_km, back = planned_leg(end, crew["base"], crew["speed"]) if return_to_base else (0, 0)
            finish = crew["used"] + travel + task["inspection"]
            if finish + back <= crew["budget"]:
                choices.append((travel, finish, i, km, back, back_km))
        if not choices:
            unassigned.append({**task, "reason": "各班组剩余时间不足以完成该路段"})
            continue
        travel, finish, i, km, back, back_km = min(choices)
        crew = crews[i]
        crew["km"] += km
        crew.update(used=finish, point=end, return_minutes=back, return_km=back_km)
        crew["stops"].append({**task, "leg": travel, "arrival": finish - task["inspection"], "finish": finish})
        assigned += 1
    return crews, unassigned
