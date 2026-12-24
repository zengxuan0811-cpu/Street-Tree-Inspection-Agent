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

from dispatch import RECENT_STATES


PHOTO_LIMIT = 4 * 1024 * 1024


def clock(plan, minutes=0):
    return (plan["at"] + timedelta(minutes=minutes)).strftime("%Y-%m-%d %H:%M")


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
    route = route_for(crew, plan["return_to_base"])
    sequence = " → ".join(escape(point["label"]) for point in route)
    rows = []
    for index, stop in enumerate(crew["stops"], 1):
        road = stop["road"]
        items = "".join(f"<li>{escape(check)}</li>" for check in stop["checks"])
        location = f"{road['lng']:.6f}°E，{road['lat']:.6f}°N"
        rows.append(f"<tr><td>{index}</td><td><strong>{escape(road['map_name'])}</strong><br>"
                    f"{escape(road['range'] or '')}<br>{escape(stop['id'])}<br>"
                    f"<a href=\"{map_link(road['lat'], road['lng'])}\">{location}</a></td>"
                    f"<td>{clock(plan, stop['arrival'])}<br>检查约 {stop['inspection']} 分钟</td>"
                    f"<td><ul>{items}</ul><p>{escape('；'.join(stop['evidence']))}</p></td></tr>")
    used = crew["used"] + crew["return_minutes"]
    mode = "历史推演" if plan["historical"] else "风前部署"
    return f"""<!doctype html><html lang="zh-CN"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(crew['name'])} · 巡检任务单</title>
<style>body{{font:16px/1.6 system-ui,sans-serif;color:#25382d;margin:2rem auto;max-width:1050px;padding:0 1rem}}
h1{{font-family:serif}}table{{width:100%;border-collapse:collapse}}td,th{{padding:.65rem;border:1px solid #cbd5c9;text-align:left;vertical-align:top}}
th{{background:#e5ede4}}ul{{margin:0;padding-left:1.3rem}}p{{margin:.4rem 0}}@media print{{tr{{break-inside:avoid}}button{{display:none}}}}</style>
<h1>{escape(crew['name'])} · 巡检任务单</h1>
<p>{mode} · {escape(plan['area'])} · {escape(plan['weather']['title'])} · 计划 {plan['id']}</p>
<p>出发 {clock(plan)} · 可排 {crew['budget']} 分钟 · 预计占用 {used} 分钟 · {len(crew['stops'])} 处</p>
<p>访问路线　{sequence}</p>
<p>到达时间按路段距离及队伍速度估算。请现场核对道路通行与作业条件。</p>
<table><thead><tr><th>顺序</th><th>地点与路段</th><th>预计抵达（北京时间）</th><th>检查事项及依据</th></tr></thead><tbody>{''.join(rows)}</tbody></table>
{'<p>本班组暂无可分配路段。</p>' if not rows else ''}
<button onclick="window.print()">打印 / 保存 PDF</button></html>"""


def crew_package(plan, crew):
    stops = [{"id": item["id"], "checks": item["checks"]} for item in crew["stops"]]
    return json.dumps({"version": 1, "plan": plan["id"], "historical": plan["historical"],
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
        stops.append({"id": key, "road": segments[key], "checks": checks[:20]})
    return {"id": package["plan"], "historical": package["historical"],
            "crews": [{"id": source["id"], "name": str(source["name"])[:100], "stops": stops}]}


def field_archive(plan, entries):
    table = io.StringIO()
    writer = csv.writer(table)
    writer.writerow(["路段ID", "道路", "班组", "状态", "记录时间", "位置", "备注", "照片"])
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
            fields = [row["road_id"], row["road"], row["crew"], row["status"], row["time"],
                      row["location"], row["note"], "、".join(photos)]
            writer.writerow(["'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value for value in fields])
        archive.writestr("现场回执.csv", table.getvalue().encode("utf-8-sig"))
        archive.writestr("records.json", json.dumps({"version": 1, "plan": plan["id"],
                                                   "historical": plan["historical"], "entries": records}, ensure_ascii=False))
    return output.getvalue()


def archive_observations(data, roads, now):
    """Reuse user-owned observations without extracting files or trusting archive paths."""
    with ZipFile(io.BytesIO(data)) as archive:
        manifest = archive.getinfo("records.json")
        if manifest.file_size > 2 * 1024 * 1024:
            raise ValueError("回执索引文件过大。")
        payload = json.loads(archive.read(manifest))
    if payload.get("version") != 1 or payload.get("historical") is not False:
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
