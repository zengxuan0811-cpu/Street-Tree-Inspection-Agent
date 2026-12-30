"""Printable crew sheets and portable field records."""

import csv
import io
import json
import re
from datetime import datetime, timedelta
from html import escape
from pathlib import PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile

from PIL import Image

from briefing import brief_page, fact, receipt_brief, route_diagram
from dispatch import RECENT_STATES


PHOTO_LIMIT = 4 * 1024 * 1024
EMERGENCY_NOTE = "待命方案。现场核验风况、道路管制和作业条件后再出发。强风期间避开危险树木，按主管部门要求暂停露天作业。"


def clock(plan, minutes=0):
    return (plan["at"] + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M")


def visit_time(plan, minutes):
    if plan.get("emergency"):
        return f"出发后 {minutes} 分钟"
    estimate = plan["at"] + timedelta(minutes=minutes)
    return estimate.strftime("%m-%d %H:%M" if estimate.date() != plan["at"].date() else "%H:%M")


def route_for(crew, back):
    route = [{**crew["start"], "label": "出发 · " + crew["start"]["name"]}]
    for index, stop in enumerate(crew["stops"], 1):
        road = stop["road"]
        route.append({"lat": road["lat"], "lng": road["lng"], "label": f"{index} · {road['map_name']}"})
    if back and crew["stops"]:
        route.append({**crew["start"], "label": "返回 · " + crew["start"]["name"]})
    return route


def map_link(lat, lng):
    return f"https://www.openstreetmap.org/?mlat={lat:.6f}&amp;mlon={lng:.6f}#map=17/{lat:.6f}/{lng:.6f}"


def crew_sheet(plan, crew):
    stops = crew["stops"]
    start = crew["start"]
    back = plan["return_to_base"]
    elapsed = crew["used"] + crew["return_minutes"]
    mode = ("模拟演练" if plan.get("simulated") else "历史推演" if plan["historical"]
            else "应急响应" if plan.get("emergency") else "风前部署")
    title = f"{crew['name']} · 巡检简报"
    context = f"{mode} · {plan['area']} · {clock(plan)}（北京时间）"
    facts = (
        ("出发地", start["name"]),
        ("检查路段", f"{len(stops)} 段"),
        ("预计占用 / 可排", f"{elapsed} / {crew['budget']} 分钟"),
        ("预计返回" if back else "预计结束", visit_time(plan, elapsed) if stops else "—"),
    )
    summary = "".join(fact(*item) for item in facts)
    weather = plan["weather"]
    weather_lines = [weather["title"]]
    if weather.get("max_gust_mps") is not None:
        weather_lines.append(f"范围内阵风峰值 {weather['max_gust_mps']:.1f} m/s")
    if weather.get("first_wind"):
        if plan.get("emergency"):
            weather_lines.append(f"当前小时预计达到 {weather['trigger']:g} m/s 调度触发值，按应急响应排程"
                                 if "trigger" in weather else "大风时段已开始，按应急响应排程")
        else:
            weather_lines.append(f"预计风前窗口至 {weather['first_wind']:%m-%d %H:%M}")
    note = f'<p class="weather-note">{escape(" · ".join(weather_lines))}</p>'
    if plan.get("emergency"):
        note += f'<p class="weather-note emergency-note">{escape(EMERGENCY_NOTE)}</p>'
    departure = "待命" if plan.get("emergency") else clock(plan)[11:]
    itinerary = [f'<li><time>{departure}</time>出发地 · {escape(start["name"])}</li>']
    cards = []
    for index, stop in enumerate(stops, 1):
        road = stop["road"]
        arrival = visit_time(plan, stop["arrival"])
        name = escape(road["map_name"])
        itinerary.append(f'<li><time>{arrival}</time><a href="#stop-{index}">{index}. {name}</a></li>')
        items = "".join(f"<li>{escape(check)}</li>" for check in stop["checks"])
        location = f"{road['lng']:.5f}°E，{road['lat']:.5f}°N"
        grade = escape(stop["level"] or "待复核")
        cards.append(f'<article class="stop-card" id="stop-{index}"><div class="stop-top">'
                     f'<h3>{index}. {name}</h3><strong class="status">{grade}</strong></div>'
                     f'<p class="meta">预计到达 {arrival} · 检查 {stop["inspection"]} 分钟 · {escape(road["range"] or "")}</p>'
                     f'<p><a class="map-link" href="{map_link(road["lat"], road["lng"])}">打开点位地图 · {location}</a></p>'
                     f'<ul>{items}</ul><p class="evidence">{escape(" · ".join(stop["evidence"]))}</p></article>')
    if back and stops:
        itinerary.append(f'<li><time>{visit_time(plan, elapsed)}</time>返回出发地</li>')
    if stops:
        diagram = route_diagram(route_for(crew, back), stops)
        body = (f'<h2>访问顺序</h2><div class="route-layout"><figure>{diagram}'
                f'<figcaption>实线为目标路段，虚线为站点访问顺序。</figcaption></figure>'
                f'<ol class="itinerary">{"".join(itinerary)}</ol></div>'
                f'<h2>逐站检查</h2>{"".join(cards)}')
    else:
        body = "<p>本班组暂无可分配路段。</p>"
    foot = (f'<p class="footnote">计划 {escape(plan["id"])} · 到达时间按代表点距离与班组速度估算。'
            f'出发前请核对通行路线和现场作业条件。</p>')
    return brief_page(title, context, summary, note + body + foot)


def crew_package(plan, crew):
    stops = []
    for item in crew["stops"]:
        stop = {"id": item["id"], "checks": item["checks"]}
        if type(item.get("arrival")) is int and plan.get("at"):
            stop["eta"] = visit_time(plan, item["arrival"])
        if type(item.get("inspection")) is int:
            stop["inspection"] = item["inspection"]
        stops.append(stop)
    start = {key: crew["start"][key] for key in ("name", "lat", "lng")} if crew.get("start") else None
    return json.dumps({"version": 1, "plan": plan["id"], "historical": plan["historical"],
                       "start": start, "return_to_base": bool(plan.get("return_to_base")),
                       "simulated": bool(plan.get("simulated")), "emergency": bool(plan.get("emergency")),
                       "crew": {"id": crew["id"], "name": crew["name"], "stops": stops}},
                      ensure_ascii=False, indent=2)


def parse_crew_package(data, segments):
    if len(data) > 1024 * 1024:
        raise ValueError("班组交接文件过大。")
    package = json.loads(data)
    if package["version"] != 1 or not re.fullmatch(r"[0-9a-f]{10}", package["plan"]) or type(package["historical"]) is not bool:
        raise ValueError("无效的计划编号。")
    source = package["crew"]
    if not re.fullmatch(r"team_\d{1,2}", source["id"]) or not 1 <= len(source["stops"]) <= 200:
        raise ValueError("无效的班组或站点列表。")
    stops = []
    seen = set()
    for item in source["stops"]:
        key = item["id"]
        if key in seen or key not in segments or segments[key]["jurisdiction"] == "区外参照":
            raise ValueError("存在重复或无效路段。")
        seen.add(key)
        checks = item["checks"]
        if not isinstance(checks, list) or any(not isinstance(check, str) for check in checks):
            raise ValueError("无效的检查事项。")
        stop = {"id": key, "road": segments[key], "checks": checks[:20]}
        eta, inspection = item.get("eta"), item.get("inspection")
        if isinstance(eta, str) and re.fullmatch(r"(?:\d{2}-\d{2} )?(?:[01]\d|2[0-3]):[0-5]\d|出发后 \d{1,3} 分钟", eta):
            stop["eta"] = eta
        if type(inspection) is int and 1 <= inspection <= 720:
            stop["inspection"] = inspection
        stops.append(stop)
    crew = {"id": source["id"], "name": str(source["name"])[:100], "stops": stops}
    start = package.get("start")
    if start:
        lat, lng = start["lat"], start["lng"]
        if not (isinstance(lat, (int, float)) and -90 <= lat <= 90
                and isinstance(lng, (int, float)) and -180 <= lng <= 180):
            raise ValueError("无效的出发地。")
        crew["start"] = {"name": str(start["name"])[:150], "lat": lat, "lng": lng}
    return {"id": package["plan"], "historical": package["historical"], "simulated": package.get("simulated") is True,
            "emergency": package.get("emergency") is True, "return_to_base": package.get("return_to_base") is True,
            "crews": [crew]}


def field_archive(plan, entries):
    table = io.StringIO()
    writer = csv.writer(table)
    writer.writerow(["路段ID", "道路", "树号", "班组", "状态", "记录时间", "位置", "备注", "照片"])
    output = io.BytesIO()
    records = []
    with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
        for index, row in enumerate(entries, 1):
            photos = []
            for photo_no, (suffix, contents) in enumerate(row["photos"], 1):
                path = f"photos/{index:03d}-{photo_no}.{suffix}"
                archive.writestr(path, contents)
                photos.append(path)
            records.append({**row, "photos": photos})
            fields = [row["road_id"], row["road"], row.get("tree_id", ""), row["crew"], row["status"], row["time"],
                      row["location"], row["note"], "、".join(photos)]
            writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value for value in fields])
        archive.writestr("现场回执.csv", table.getvalue().encode("utf-8-sig"))
        archive.writestr("现场回执.html", receipt_brief(plan, records))
        archive.writestr("records.json", json.dumps({"version": 1, "plan": plan["id"],
                                                   "historical": plan["historical"], "simulated": bool(plan.get("simulated")),
                                                   "emergency": bool(plan.get("emergency")),
                                                   "entries": records}, ensure_ascii=False))
    return output.getvalue()


def archive_observations(data, roads, now):
    """Reuse user-owned observations without extracting files or trusting archive paths."""
    with ZipFile(io.BytesIO(data)) as archive:
        manifest = archive.getinfo("records.json")
        if manifest.file_size > 2 * 1024 * 1024:
            raise ValueError("回执索引文件过大。")
        payload = json.loads(archive.read(manifest))
    if payload.get("version") != 1 or payload.get("historical") is not False or payload.get("simulated") is True:
        raise ValueError("请选择风前部署导出的现场回执。")
    observations = {}
    for row in payload["entries"]:
        if row["road_id"] not in roads or row["status"] not in RECENT_STATES:
            continue
        timestamp = datetime.fromisoformat(row["time"])
        if timestamp.tzinfo or timestamp > now:
            continue
        note = "；".join(text for text in (str(row.get("location") or ""), str(row.get("note") or "")) if text)
        entry = {"time": timestamp.isoformat(), "status": row["status"], "note": note[:180]}
        previous = observations.get(row["road_id"])
        if not previous or entry["time"] > previous["time"]:
            observations[row["road_id"]] = entry
    return observations


def photo_type(filename, content):
    suffix = PurePosixPath(filename).suffix.lower().lstrip(".")
    if not content or len(content) > PHOTO_LIMIT:
        raise ValueError("每张照片须小于或等于 4 MB。")
    formats = {"jpg": "JPEG", "jpeg": "JPEG", "png": "PNG", "webp": "WEBP"}
    try:
        with Image.open(io.BytesIO(content)) as image:
            if formats.get(suffix) != image.format or image.width * image.height > 36_000_000:
                raise ValueError("照片格式不匹配或像素超过 3600 万。")
            image.verify()
    except (OSError, SyntaxError, Image.DecompressionBombError) as error:
        raise ValueError("请上传有效的 JPEG、PNG 或 WebP 照片。") from error
    return "jpg" if suffix == "jpeg" else suffix
