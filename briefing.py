"""Self-contained briefing pages for phones and A4 printing."""

import base64
from functools import cache
from html import escape
from math import cos, radians
from pathlib import Path


STATIC = Path(__file__).resolve().parent / "static"


@cache
def brief_assets():
    return ((STATIC / "briefing.css").read_text(encoding="utf-8"),
            base64.b64encode((STATIC / "street-tree.webp").read_bytes()).decode("ascii"))


def brief_page(title, context, summary, body):
    css, tree = brief_assets()
    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)} · 行道树巡检调度智能体</title><style>{css}</style></head>
<body><main><header class="brief-cover"><div><p class="imprint">行道树巡检调度智能体 · 北京丰台</p>
<h1>{escape(title)}</h1><p class="context">{escape(context)}</p></div>
<img alt="" src="data:image/webp;base64,{tree}"></header>
<div class="toolbar"><button type="button" onclick="window.print()">打印 / 保存 PDF</button></div>
<dl class="brief-facts">{summary}</dl>{body}</main></body></html>"""


def fact(label, value):
    return f"<div><dt>{escape(label)}</dt><dd>{escape(str(value))}</dd></div>"


def route_diagram(route, stops):
    """Draw the supplied road geometry and visit order in a local projection."""
    paths = []
    for stop in stops:
        geometry = stop["road"].get("geometry")
        if geometry:
            lines = geometry["coordinates"]
            paths.extend(lines if geometry["type"] == "MultiLineString" else [lines])
    route_points = [(point["lng"], point["lat"]) for point in route]
    coords = [*route_points, *(point for line in paths for point in line)]
    west, south = min(p[0] for p in coords), min(p[1] for p in coords)
    east, north = max(p[0] for p in coords), max(p[1] for p in coords)
    longitude_scale = cos(radians((south + north) / 2))
    scale = min(548 / max((east - west) * longitude_scale, .0001), 206 / max(north - south, .0001))

    def project(point):
        lng, lat = point
        x = 310 + (lng - (east + west) / 2) * longitude_scale * scale
        y = 126 - (lat - (north + south) / 2) * scale
        return round(x, 1), round(y, 1)

    def path(points, css_class):
        vertices = " ".join(f"{x},{y}" for x, y in map(project, points))
        return f'<polyline class="{css_class}" points="{vertices}" />'

    lines = "".join(path(road, "road-line") for road in paths)
    numbered = []
    for index, (x, y) in enumerate(map(project, route_points[:len(stops) + 1])):
        label = str(index) if index else "起"
        css_class = "stop-dot" if index else "start-dot"
        numbered.append(f'<circle class="{css_class}" cx="{x}" cy="{y}" r="10" />'
                        f'<text x="{x}" y="{y + 3.7:.1f}">{label}</text>')
    return (f'<svg class="route-drawing" viewBox="0 0 620 252" aria-label="巡检路段和编号访问顺序示意图" role="img">'
            f'<defs><pattern id="map-dots" width="17" height="17" patternUnits="userSpaceOnUse">'
            f'<circle cx="2" cy="2" r=".9" fill="#c9cfbd" /></pattern></defs>'
            f'<rect width="620" height="252" fill="url(#map-dots)" />{lines}{path(route_points, "visit-line")}{"".join(numbered)}'
            f'<path class="north-arrow" d="M586 32l7-13 7 13-7-3z" /><text class="north-text" x="593" y="47">北</text></svg>')


def receipt_brief(plan, entries):
    sections = []
    for row in entries:
        photos = "".join(f'<a href="{escape(path)}"><img alt="现场记录照片" src="{escape(path)}" loading="lazy"></a>'
                         for path in row["photos"])
        gallery = f'<div class="photo-grid">{photos}</div>' if photos else ""
        tone = {"发现隐患": "attention", "需要复查": "pending"}.get(row["status"], "normal")
        sections.append(f'<article class="stop-card"><div class="stop-top"><h2>{escape(row["road"])}</h2>'
                        f'<strong class="status {tone}">{escape(row["status"])}</strong></div>'
                        f'<p class="meta">{escape(row["crew"])} · {escape(row["time"].replace("T", " "))}</p>'
                        f'<p>{escape(row["location"])}</p><p class="notes">{escape(row["note"])}</p>{gallery}</article>')
    summary = "".join(fact(label, sum(row["status"] == label for row in entries))
                      for label in ("正常", "发现隐患", "需要复查"))
    return brief_page("现场巡检回执", f"计划 {plan['id']} · {len(entries)} 条登记", summary, "".join(sections))
