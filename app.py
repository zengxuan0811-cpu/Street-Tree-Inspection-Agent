import base64
import csv
import gzip
import io
import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone
from functools import partial
from html import escape
from math import isfinite
from pathlib import Path
from secrets import token_urlsafe
from urllib.parse import urlencode
from xml.etree.ElementTree import ParseError
from uuid import uuid4
from zipfile import BadZipFile

import requests
import streamlit as st

from crew_exchange import LINK_HOURS, CrewExchange, qr_image
from dispatch import FILING_ID, RECENT_STATES, allocate, historical_evidence, rank_roads, scoped_roads
from forecast import HOUR, MONITOR_HOURS, forecast_points, get_gust_forecast, pre_wind_window
from map_layers import layer_geometry
from patrol_monitor import imminent_example, map_overview, monitor_snapshot
from patrol_progress import map_progress, station_receipts
from patrol_records import Ledger, WORKSPACE, clean_backup, clean_profile, import_records, status_observations
from paperwork import (EMERGENCY_NOTE, clock, crew_package, crew_sheet, field_archive,
                       map_link, parse_crew_package, photo_type, route_for, visit_time)
from presentation import show_backtest, show_dispatch_brief, show_network, show_timeline
from road_network import RoadNetwork
from route_review import adopt_route, coverage, minutes_used, reorder_crew, route_snapshot_key, supplemental_routes


ROOT = Path(__file__).resolve().parent
APP_TITLE = "行道树巡检调度智能体"
BEIJING = timezone(timedelta(hours=8))
HISTORY_DEFAULT = "BJ-676474"
CASE_PLACES = ("0_5453410797", "0_5158580594")
PUBLIC_APP = "https://zengxuan0811-cpu-street-tree-inspection-agent-app-tshpmh.streamlit.app/"
WIND_GUIDANCE = "https://yjglj.beijing.gov.cn/art/2022/10/31/art_2746_244058.html"
LIVE, HISTORY = "风前部署", "历史推演"
HOME, DESK, RESULT, FIELD, EVIDENCE = "监测预警", "安排巡检", "巡检任务", "现场回执", "复盘证据"
SCREENS = [HOME, DESK, RESULT, FIELD, HISTORY, EVIDENCE]
RANK_COLUMNS = {"路段ID", "道路名称", "起止范围", "优先分", "优先级", "排序依据"}


def now_beijing():
    return datetime.now(BEIJING).replace(tzinfo=None, second=0, microsecond=0)


@st.cache_resource
def datasets():
    with gzip.open(ROOT / "data/segment_catalog.json.gz", "rt", encoding="utf-8") as stream:
        catalog = json.load(stream)
    with gzip.open(ROOT / "data/ranking_full.csv.gz", "rt", encoding="utf-8-sig", newline="") as stream:
        ranking = {row["路段ID"]: row for row in csv.DictReader(stream)}
    fields = ("树库树点数", "树高均值_m", "大树占比")
    trees = {key: {field: row.get(field) for field in fields} for key, row in ranking.items() if row.get("树库树点数")}
    with (ROOT / "data/place_index.csv").open(encoding="utf-8", newline="") as stream:
        places = {row["id"]: {"name": row["name"], "category": row["category"], "lat": float(row["lat"]),
                               "lng": float(row["lng"]), "source": "搜索", "zoom": 15} for row in csv.DictReader(stream)}
    return catalog, ranking, trees, places


@st.cache_data(show_spinner=False)
def review_dataset():
    return json.loads((ROOT / "data/review_events.json").read_text(encoding="utf-8"))


@st.cache_resource
def crew_exchange():
    return CrewExchange()


@st.cache_resource(show_spinner=False)
def road_network(walking):
    catalog, _, _, _ = datasets()
    return RoadNetwork(catalog["segments"], walking=walking)


@st.cache_data(show_spinner=False, max_entries=60)
def network_legs(points, walking):
    network = road_network(walking)
    return [network.route(start, end) for start, end in zip(points, points[1:])]


@st.cache_data(ttl=300, max_entries=24, show_spinner=False)
def live_forecast(points, hours, forecast_hour):
    # The cache rolls over at the next hour as well as at its time limit.
    return get_gust_forecast(points, hours), now_beijing()


@st.cache_data(show_spinner=False)
def artwork(name):
    return base64.b64encode((ROOT / "static" / f"{name}.webp").read_bytes()).decode("ascii")


@st.cache_resource
def ledger():
    return Ledger()


@st.cache_resource(show_spinner=False)
def town_roads():
    return scoped_roads(datasets()[0]["segments"])


def default_profile(places):
    teams = exercise_teams(places)
    return {"teams": [{**team, "name": name} for team, name in zip(teams, ("巡检一班", "巡检二班"))],
            "maximum": 30, "back": True, "threshold": 13.9, "default_profile": True}


def operator_profile(places):
    stored = ledger().profile(st.session_state.workspace)
    profile = clean_profile(stored)
    return profile or default_profile(places)


def apply_profile(data):
    values = {"cfg_count": len(data["teams"]), "cfg_maximum": data["maximum"], "cfg_back": data["back"],
              "cfg_trigger": data["threshold"]}
    for i, team in enumerate(data["teams"], 1):
        values.update({f"cfg_name_{i}": team["name"], f"cfg_minutes_{i}": team["minutes"], f"cfg_speed_{i}": team["speed"]})
        st.session_state.locations[team["id"]] = team["start"]
    st.session_state.next_settings = values


def restore_workspace(segments, places):
    state = st.session_state.get("device_workspace", {})
    packet = state.get("restored") if state else None
    if not isinstance(packet, dict) or not WORKSPACE.fullmatch(str(packet.get("workspace", ""))):
        return
    previous = packet["workspace"]
    if previous == st.session_state.workspace:
        return
    st.session_state.workspace = previous
    backup = clean_backup(packet.get("records"), segments, now_beijing())
    ledger().restore(previous, backup)
    if not ledger().profile(previous) and (profile := clean_profile(packet.get("profile"))):
        ledger().update_profile(previous, profile)
    apply_profile(operator_profile(places))
    return True


def show_home():
    st.html(f'''<header class="wind-hero">
        <div class="wind-intro"><p class="wind-place">北京 · 丰台</p>
        <h1 aria-label="{APP_TITLE}">{APP_TITLE[:5]}<br>{APP_TITLE[5:]}</h1>
        <p class="wind-subtitle">大风预警与班组作业</p></div>
        <div class="wind-scene">
        <img alt="丰台林荫道路与现场巡检场景示意" src="data:image/webp;base64,{artwork('street-before-wind')}">
        <div class="hero-scope"><span>丰台巡检路网</span><strong>{len(town_roads()):,}<small> 段</small></strong></div>
        <div class="hero-flow" aria-label="巡检流程"><span>阵风监测</span><span>班组派单</span><span>现场回执</span></div>
        <span class="scene-note">巡检场景示意</span></div></header>''')


def home_actions():
    with st.container(border=True):
        left, right = st.columns([2.5, 1], vertical_alignment="center")
        left.markdown("#### 模拟提前一小时预警")
        left.caption("单独体验自动判断影响范围、生成方案和手机接单。演练不会写入实际台账。")
        if right.button("启动提前预警演练", width="stretch"):
            start_demo_alert()


def set_screen(screen):
    remember_screen(screen)
    st.session_state.screen = screen


def remember_screen(screen):
    previous = st.session_state.get("active_screen", HOME)
    if screen != previous:
        st.session_state.nav_trail = [*st.session_state.nav_trail[-11:], previous]
        st.session_state.active_screen = screen


def go_back():
    if st.session_state.nav_trail:
        previous = st.session_state.nav_trail.pop()
        st.session_state.active_screen = previous
        st.session_state.screen = previous


def saved_input(key, default=None):
    return st.session_state.dispatch_inputs.get(key, default)


def saved_index(key, options, default=None):
    value = saved_input(key, default)
    return options.index(value) if value in options else 0


def crew_label(crew):
    number = crew["id"].removeprefix("team_")
    return f"班组 {number} · {crew['name'] or '待命名'}"


def remember_place(key, places):
    value = st.session_state.get(f"place_{key}")
    if value in places:
        st.session_state.locations[key] = places[value]


def remember_point(key):
    state = st.session_state.get(f"map_{key}")
    if not state or not state.get("picked"):
        return
    point = state["picked"]
    try:
        lat, lng = float(point["lat"]), float(point["lng"])
        zoom = max(9, min(18, float(point["zoom"])))
    except (ValueError, TypeError, KeyError):
        return
    if 39.5 <= lat <= 40.1 and 115.8 <= lng <= 116.8 and isfinite(zoom):
        st.session_state.locations[key] = {"lat": lat, "lng": lng, "zoom": zoom, "source": "地图点选",
                                           "name": f"地图选点 {lng:.5f}°E，{lat:.5f}°N"}
        st.session_state.pop(f"place_{key}", None)


def remember_coordinates(key):
    lat, lng = st.session_state[f"lat_{key}"], st.session_state[f"lng_{key}"]
    st.session_state.locations[key] = {"lat": lat, "lng": lng, "zoom": 15, "source": "坐标输入",
                                       "name": f"坐标 {lng:.5f}°E，{lat:.5f}°N"}
    st.session_state.pop(f"place_{key}", None)


def pick_location(key, places, label):
    st.selectbox(label, list(places), index=None, key=f"place_{key}",
                 format_func=lambda value: f"{places[value]['name']} · {places[value]['category']}",
                 placeholder="输入地点名称，例如丰台站、南苑医院", on_change=remember_place, args=(key, places))
    selected = st.session_state.locations.get(key)
    map_widget(key=f"map_{key}", data={"selected": selected, "hint": "在地图上点击班组出发地点。"},
               on_picked_change=partial(remember_point, key))
    if selected:
        st.caption(f"已选 · {selected['name']} · {selected['source']}")
    with st.expander("输入经纬度"):
        lat, lng = st.columns(2)
        lat.number_input("纬度 °N", 39.5, 40.1, float((selected or {}).get("lat", 39.855)),
                         format="%.6f", key=f"lat_{key}")
        lng.number_input("经度 °E", 115.8, 116.8, float((selected or {}).get("lng", 116.277)),
                         format="%.6f", key=f"lng_{key}")
        st.button("确认坐标", key=f"coord_{key}", on_click=remember_coordinates, args=(key,))
    return selected


def recorded_weather(key, record):
    issued = datetime.fromisoformat(record["issued_at"])
    forecast_at = record.get("forecast_at")
    gust = record.get("max_gust_mps") if forecast_at and datetime.fromisoformat(forecast_at) <= issued else None
    return {"id": key, "title": record["kind"] + record["level"] + "预警", "level": record["level"],
            "max_gust_mps": gust, "source": "2023–2024 历史预警库", "evidence_at": issued,
            "impact_period": record.get("impact_period")}


def historical_inputs(warnings):
    ids = sorted((key for key, item in warnings.items() if "大风" in item["kind"]),
                 key=lambda key: warnings[key]["issued_at"], reverse=True)
    key = st.selectbox("历史预警", ids, index=saved_index("cfg_history", ids, HISTORY_DEFAULT), key="cfg_history", format_func=lambda i:
                       f"{warnings[i]['issued_at'][:16].replace('T', ' ')} · {warnings[i]['kind']}{warnings[i]['level']} · {i}")
    record = warnings[key]
    issued = datetime.fromisoformat(record["issued_at"])
    end = datetime.fromisoformat(record["valid_until"]) if record["valid_until"] else None
    time_key = f"cfg_history_at_{key}"
    at = st.datetime_input("历史调度时刻（北京时间）", saved_input(time_key, issued), key=time_key)
    if record["description"]:
        st.write(record["description"])
    st.caption(f"预警范围 · {record['area'] or '待核对'}　｜　丰台适用范围 · {record['coverage'] or '待核对'}")
    if record["reference"]:
        st.markdown(f"[查看预警原文]({record['reference']})")
    if record.get("forecast_status"):
        st.caption(f"历史预报数据核验 · {record['forecast_status']}")
    upload = st.file_uploader("该预警的历史排序 CSV（可选）", type=["csv"], key=f"history_ranking_{key}")
    errors = []
    if at is None or at < issued or (end and at >= end):
        errors.append("历史调度时刻须在这条预警发布后、结束前。")
    return at, recorded_weather(key, record), upload, errors


def notice_inputs():
    base = st.session_state.base_time
    left, right = st.columns([2, 1])
    title = left.text_input("公告名称", saved_input("cfg_notice", ""), placeholder="例如 丰台区大风蓝色预警", key="cfg_notice").strip()
    levels = ["蓝色", "黄色", "橙色", "红色", "原文未标明"]
    level = right.selectbox("预警等级", levels, index=saved_index("cfg_level", levels), key="cfg_level")
    left, middle, right = st.columns(3)
    issued = left.datetime_input("公告发布时间", saved_input("cfg_issued", base), key="cfg_issued")
    start = middle.datetime_input("预计大风开始", saved_input("cfg_start", base + timedelta(hours=4)), key="cfg_start")
    end = right.datetime_input("预计大风结束", saved_input("cfg_end", base + timedelta(hours=24)), key="cfg_end")
    left, right = st.columns(2)
    gust = left.number_input("公告预计最大阵风（m/s，可留空）", 0.0, 80.0, value=saved_input("cfg_gust"), step=0.5, key="cfg_gust")
    reference = right.text_input("公告来源", saved_input("cfg_reference", ""),
                                 placeholder="发布机构、公告编号或网址", key="cfg_reference").strip()
    errors = []
    if not title or not reference:
        errors.append("请填写正式预警的名称和来源。")
    if any(value is None for value in (issued, start, end)) or not start < end or issued >= end:
        errors.append("请核对公告发布时间及预计大风起止时段。")
    elif issued > now_beijing():
        errors.append("公告发布时间晚于当前时间。")
    elif end <= now_beijing():
        errors.append("此公告已结束，请录入新的预警。")
    return {"title": title, "level": level, "source": reference, "first_wind": start,
            "issued": issued, "end": end, "max_gust_mps": gust}, errors


def team_inputs(places):
    columns = st.columns([1, 1, 2])
    count = columns[0].number_input("可用班组数", 1, 10, saved_input("cfg_count", 2), key="cfg_count")
    maximum = columns[1].number_input("本批路段数上限", 1, 200, saved_input("cfg_maximum", 30), key="cfg_maximum")
    back = columns[2].checkbox("工时预留返回出发点", value=saved_input("cfg_back", True), key="cfg_back")
    teams = []
    for index in range(1, count + 1):
        key = f"team_{index}"
        name, minutes, speed = st.columns([2, 1, 1])
        name_key, minutes_key, speed_key = f"cfg_name_{index}", f"cfg_minutes_{index}", f"cfg_speed_{index}"
        team = {"id": key, "name": name.text_input(f"班组 {index} 名称", saved_input(name_key, f"巡检组 {index}"), key=name_key).strip(),
                "minutes": minutes.number_input(f"班组 {index} 可用分钟", 1, 720, saved_input(minutes_key, 180), 15, key=minutes_key),
                "speed": speed.number_input(f"班组 {index} 计划速度（km/h）", 3, 65, saved_input(speed_key, 25), 1, key=speed_key)}
        teams.append(team)
    options = {team["id"]: crew_label(team) for team in teams}
    selected = st.selectbox("为哪个班组选出发地", list(options), format_func=options.__getitem__)
    pick_location(selected, places, "搜索班组出发地")
    for team in teams:
        team["start"] = st.session_state.locations.get(team["id"])
    st.caption("　｜　".join(f"{crew_label(team)} · {team['start']['name'] if team['start'] else '待设置出发地'}" for team in teams))
    return teams, maximum, back


def csv_ranking(upload, warning_id):
    source = csv.DictReader(io.StringIO(upload.getvalue().decode("utf-8-sig")))
    if missing := RANK_COLUMNS - set(source.fieldnames or []):
        raise ValueError("排序 CSV 缺少列 " + "、".join(sorted(missing)))
    result = {}
    has_id = "预警ID" in (source.fieldnames or [])
    for row in source:
        if has_id and (row["预警ID"] or "").strip() != warning_id:
            continue
        key = (row["路段ID"] or "").strip()
        if not key or key in result:
            raise ValueError("排序 CSV 的路段 ID 为空或重复。")
        score = float(row["优先分"] or "nan")
        if not isfinite(score):
            raise ValueError("排序 CSV 含无效的优先分。")
        result[key] = {**row, "优先分": score}
    if not result:
        raise ValueError("排序 CSV 没有对应本次预警的记录。")
    return result


def snapshot_ranking(records, roads, filings, cutoff):
    result = {}
    for road_id in records.keys() & roads.keys():
        row = records[road_id]
        evidence = " ".join(str(row.get(field) or "") for field in ("历史备案号", "排序依据", "排序依据_简", "证据引用"))
        published = [filings.get(ref.upper(), {}).get("published_at") for ref in FILING_ID.findall(evidence)]
        if all(date and date <= cutoff.isoformat() for date in published):
            result[road_id] = {**row, "优先分": float(row["优先分"])}
    return result


def run_plan(catalog, ranking, trees, historical, at, weather, area, teams, maximum, back, upload=None,
             snapshot=None, use_history=False):
    cutoff = weather["evidence_at"] if historical else at
    universe = scoped_roads(catalog["segments"], cutoff=cutoff, historical=historical)
    roads = universe
    if not roads:
        raise ValueError("此时点没有可用的丰台区路段。")
    score_source = "历史备案与路段证据重新筛查" if historical else "历史备案、树木线索与本轮天气重新筛查"
    window = None
    emergency = False
    profiles = None
    if not historical and "trigger" in weather:
        snapshot = snapshot or collect_forecast(roads, at, weather["hours"], weather["trigger"], weather.get("simulated"))
        if snapshot["stage"] == "unavailable":
            raise ValueError("在线预报未返回可用的阵风数据。可核对正式预警后重新筛查。")
        profiles = snapshot["matches"]
        weather.update(samples=snapshot["cells"], first_wind=snapshot["first_wind"], fetched=snapshot["checked"],
                       max_gust_mps=snapshot["peak"], evaluated_at=at, uncertain_roads=snapshot["missing"],
                       expected=snapshot["expected"], affected=len(snapshot["affected"]))
        score_source = "历史巡检和公开工单 · 周边环境 · 阵风窗口"


    if not historical and weather.get("first_wind"):
        window, emergency = pre_wind_window(weather["first_wind"], at)

    filings = catalog["filings"]
    observed, density, unique = historical_evidence(universe, filings, cutoff)
    source = None
    if historical and upload:
        source = snapshot_ranking(csv_ranking(upload, weather["id"]), roads, filings, cutoff)
        score_source = "已上传的同预警排序 · 按时点筛选"
    elif historical and not use_history and weather["id"] == HISTORY_DEFAULT:
        source = snapshot_ranking(ranking, roads, filings, cutoff)
        score_source = "组员提供的历史排序 · 按时点筛选"
    if historical and cutoff < datetime(2024, 5, 30, 14, 10):
        # The tree summaries come from the supplied May 2024 ranking snapshot.
        trees = {}
    use_records = (not historical and not weather.get("simulated")) or (historical and use_history)
    findings = status_observations(ledger().records(st.session_state.workspace, before=cutoff if historical else None)) if use_records else {}
    if historical and use_history:
        score_source = "按回放时点使用历史台账、公开工单与路段证据"
    ranked = rank_roads(roads, observed, density, filings, trees, findings, weather, source, profiles)
    # A zero-minute pre-wind window must not starve the crews: once the wind
    # interval has started, switch to emergency response using their full shift.
    crews, unassigned = allocate(ranked, teams, maximum, None if emergency else window, back)
    return {"id": uuid4().hex[:10], "at": at, "area": area, "weather": weather, "count": len(roads), "maximum": maximum,
            "scope_center": None, "scope_radius": 0,
            "evidence_count": unique, "ranked": ranked, "crews": crews, "unassigned": unassigned,
            "assigned": sum(len(crew["stops"]) for crew in crews), "window": window, "score_source": score_source,
            "return_to_base": back, "historical": historical, "simulated": bool(weather.get("simulated")),
            "emergency": emergency}


def issue_blocker(plan, access):
    if access["failed"]:
        return "本轮计划生成失败。这里保留上一轮计划供查阅和登记回执，已暂停派单与路线更新。"
    if access["current"] is not plan:
        return "任务单已更新，请从当前计划重新打开。"
    first_wind = plan["weather"].get("first_wind")
    if plan["historical"] or plan.get("simulated"):
        return ""
    now = now_beijing()
    end = plan["weather"].get("end")
    if plan.get("emergency") and end and now >= end:
        return "录入的预警时段已结束。该应急计划可查阅和登记回执，请重新筛查后派单。"
    if not plan.get("emergency") and first_wind and now >= first_wind:
        return "风前窗口已关闭。计划可查阅和登记回执，已停止补派、路线更新和派单文件下载。"
    return ""


def publish_plan(plan):
    st.session_state.plan = plan
    st.session_state.dispatch_access.update(current=plan, failed=False)
    if not plan["historical"]:
        st.session_state["watch_demo_plan" if plan.get("simulated") else "watch_live_plan"] = plan
    for crew in plan["crews"]:
        token = st.session_state.crew_links.get((plan["id"], crew["id"]))
        if token:
            crew_exchange().update(token, crew_package(plan, crew))


def open_result(plan, detail=None):
    publish_plan(plan)
    page = EVIDENCE if detail in (WIND, TIMELINE, REVIEW) else RESULT
    st.session_state.screen_next = page
    if page == EVIDENCE:
        st.session_state.evidence_next = VIEW_REVIEW if detail == REVIEW else VIEW_BASIS
        st.session_state.basis_next = TIMELINE if detail == TIMELINE else WIND
    else:
        st.session_state.result_view_next = detail
    st.rerun()


def exercise_teams(places):
    return [{"id": f"team_{index}", "name": f"巡检组 {index}", "start": places[key], "speed": 25, "minutes": 180}
            for index, key in enumerate(CASE_PLACES, 1)]


def load_history_case(catalog, ranking, trees, places, detail=None):
    weather = recorded_weather(HISTORY_DEFAULT, catalog["warnings"][HISTORY_DEFAULT])
    at = weather["evidence_at"]
    with st.spinner("正在按历史预警和班组工时复算…"):
        plan = run_plan(catalog, ranking, trees, True, at, weather, "丰台｜历史预警范围",
                        exercise_teams(places), 30, True)
    open_result({**plan, "case": True}, detail)


def collect_forecast(roads, at, hours, threshold, simulated=False):
    points = forecast_points(roads)
    if simulated:
        raw, fetched = imminent_example(points, at, hours), None
    else:
        raw, fetched = live_forecast(points, hours, at.replace(minute=0))
    return monitor_snapshot(roads, raw, points, at, fetched, hours, threshold)


@st.cache_resource(ttl=50, max_entries=24, show_spinner=False)
def district_watch(at, threshold, demo):
    try:
        return collect_forecast(town_roads(), at, MONITOR_HOURS, threshold, demo)
    except (requests.RequestException, ValueError, TypeError):
        return None


def start_demo_alert():
    st.session_state.demo_started = now_beijing().replace(minute=10)
    st.session_state.pop("watch_demo_plan", None)
    st.rerun()


def plan_from_forecast(catalog, ranking, trees, profile, snapshot, demo=False):
    weather = {"title": "提前预警演练" if demo else "在线阵风预报", "source": "模拟气象" if demo else "Open-Meteo",
               "hours": snapshot["hours"], "trigger": snapshot["trigger"], "level": "", "simulated": demo}
    return run_plan(catalog, ranking, trees, False, snapshot["at"], weather, "北京丰台 · 达标预报格点",
                    profile["teams"], profile["maximum"], profile["back"], snapshot=snapshot)


def watch_receipts(plan):
    plan_id = plan["id"]
    local = st.session_state.field_records.get(plan_id, {}).values()
    if not plan.get("simulated"):
        store = ledger()
        owner = st.session_state.workspace
        # An app update may keep the previous version's cached store alive.
        plan_records = getattr(store, "plan_records", None)
        saved = (plan_records(owner, plan_id) if plan_records else
                 [row for row in store.records(owner) if row.get("plan") == plan_id])
        return station_receipts(saved, local, ())

    remote = []
    exchange = crew_exchange()
    reports = getattr(exchange, "reports", None)
    for crew in plan["crews"]:
        if not (token := st.session_state.crew_links.get((plan_id, crew["id"]))):
            continue
        if reports:
            remote.extend(reports(token))
        elif entry := exchange.read(token):
            remote.extend({"road_id": road, **row} for road, row in entry[1].items())
    return station_receipts((), local, remote)


def show_watch_map(snapshot, plan, draft, overlay=None):
    cells, impact = map_overview(snapshot, town_roads()) if snapshot else ([], None)
    active = plan or draft
    routes, stations, summaries = map_progress(active, watch_receipts(plan) if plan else {})
    for route in routes:
        points = tuple((point["lat"], point["lng"]) for point in route["points"])
        lines, links = [], []
        for (start, end), leg in zip(zip(points, points[1:]), network_legs(points, False)):
            if leg:
                lines.append(leg["line"])
                links.extend(leg["connectors"])
            else:
                links.append((start, end))
        route.update(lines=lines, links=links)
    if active and summaries:
        total = sum(item["stops"] for item in summaries)
        done = sum(item["reported"] for item in summaries)
        title = f"任务进度 · {plan['at']:%m-%d %H:%M} 批次" if plan else "建议路线预览"
        st.write(f"**{title} · 已回执 {done} / {total} 段**")
        crew_cards = []
        for item in summaries:
            label = escape(item["crew"])
            current = f'已回执 {item["reported"]}/{item["stops"]} · 隐患 {item["hazards"]} · 复查 {item["review"]}'
            crew_cards.append(f'<span class="progress-chip"><i style="background:{item["color"]}"></i>'
                              f'<strong>{label}</strong> {current}</span>')
        st.html(f'<div class="progress-chips">{"".join(crew_cards)}</div>')
    else:
        st.caption("生成巡检方案后，可在图上查看班组路线和现场回执。")
    st.html('<div class="watch-map-legend" aria-label="图例"><span class="impact">受影响路段</span>'
            '<span class="route">计划路线</span><span class="pending">待回执</span><span class="done">正常</span>'
            '<span class="hazard">发现隐患</span><span class="review">需要复查</span></div>')
    map_widget(key="watch_area_map", data={"selected": {"lat": 39.841, "lng": 116.256, "zoom": 11},
               "readonly": True, "inspect": True, "preserveView": "main-watch",
               "forecast": cells, "impact": impact, "imported": overlay, "crewRoutes": routes,
               "patrolStations": stations, "patrolPreview": bool(draft and not plan)})


def prepare_watch_draft(catalog, ranking, trees, profile, snapshot, demo, latest):
    signature = tuple((row["id"], row["time"], row["status"], row.get("note", "")) for row in latest)
    decision = st.session_state.get("watch_draft")
    weather = snapshot["key"], snapshot["at"], tuple(
        (item["lat"], item["lng"], item["gust"], item["first_wind"], item["missing_hours"]) for item in snapshot["cells"]
    )
    revision = demo, weather, profile, signature
    if not decision or decision["revision"] != revision:
        plan = plan_from_forecast(catalog, ranking, trees, profile, snapshot, demo)
        decision = {"revision": revision, "plan": plan}
        st.session_state.watch_draft = decision
    return decision["plan"]


WATCH_LABELS = {"later": "发现后续阵风风险", "clear": "正在监测", "alert": "风前预警",
                "current": "请核验风况后再出发", "partial": "预报缺测待核对", "unavailable": "等待在线预报"}


def show_watch_ticker(snapshot, stage, demo):
    badge = ("演练 · " if demo else "丰台 · ") + WATCH_LABELS[stage]
    parts = []
    if snapshot and snapshot["expected"]:
        onset = snapshot["expected"]
        end = onset + HOUR
        if stage == "current":
            parts.append("预计影响时段已开始，确认安全后再派出巡检班组")
        else:
            parts.append(f"预计 {onset:%m-%d %H:%M} 至 {end:%H:%M} 有达标阵风")
        parts.append(f"{len(snapshot['affected']):,} 段路纳入本轮筛查")
    elif stage == "clear":
        parts.append("当前未发现达到调度触发值的阵风")
    elif stage == "partial":
        parts.append("部分区域的预报缺测，请结合正式预警核验")
    else:
        parts.append("正在等待气象数据，恢复后会自动刷新")
    if snapshot and snapshot["peak"] is not None:
        parts.append(f"区域峰值阵风 {snapshot['peak']:.1f} m/s")
    title = escape("　｜　".join(parts))
    st.html(f'<section class="wind-ticker {"ticker-alert" if stage in ("alert", "current") else ""}" '
            f'aria-label="实时风况提醒"><span class="ticker-badge"><i aria-hidden="true"></i>{escape(badge)}</span>'
            f'<span class="ticker-window" role="status" title="{title}"><span class="ticker-track">'
            f'<span class="ticker-copy">{title}</span><span class="ticker-copy" aria-hidden="true">{title}</span>'
            f'</span></span></section>')
    return "。".join(parts)


@st.fragment(run_every="15s")
def watch_panel(catalog, ranking, trees, places, expanded=False):
    profile = operator_profile(places)
    workspace = st.session_state.workspace
    demo = st.session_state.get("demo_started")
    # The demo clock stays on one forecast snapshot so route and receipt examples are repeatable.
    snapshot = district_watch(demo or now_beijing(), 13.9 if demo else profile["threshold"], bool(demo))
    if restore_workspace(catalog["segments"], places):
        st.rerun()
    stage = snapshot["stage"] if snapshot else "unavailable"
    description = show_watch_ticker(snapshot, stage, demo)
    alert = None
    ready = stage in {"alert", "current"}
    if ready:
        key = ("demo/" if demo else "live/") + snapshot["key"]
        notified = st.session_state.get("notified_winds", [])
        if key not in notified:
            st.session_state.notified_winds = [*notified[-39:], key]
            st.toast(("演练 · " if demo else "") + WATCH_LABELS[stage], icon="🌬️")
        if not demo:
            alert = {"id": key, "title": APP_TITLE + " · " + WATCH_LABELS[stage], "message": description}
    records = ledger().records(workspace, limit=120)
    browser_profile = {} if profile.get("default_profile") else profile
    device_widget(key="device_workspace", data={"workspace": workspace, "records": records,
                  "profile": browser_profile, "alert": alert, "showControl": expanded},
                  on_restored_change=lambda: None)
    if not expanded:
        return
    if stage == "unavailable":
        st.caption("预报连接恢复后会自动更新。也可在「安排巡检」录入正式公告。")
    if snapshot and snapshot["missing"]:
        st.caption(f"{snapshot['missing']:,} 段路存在预报缺测，暂缓自动建议。")
    if stage == "current":
        st.warning(EMERGENCY_NOTE)

    plan = st.session_state.get("watch_demo_plan" if demo else "watch_live_plan")
    draft = prepare_watch_draft(catalog, ranking, trees, profile, snapshot, bool(demo), records if not demo else []) if ready else None
    if draft:
        crews = [team for team in draft["crews"] if team["stops"]]
        if crews:
            st.write(f"**建议优先巡检 {draft['assigned']} 段 · {len(crews)} 个班组**")
        else:
            st.info("受影响路段已筛出。当前出发地和可用工时不足以完成一站，可打开方案查看候补。")
    resources = "固定班组" if profile.get("default_profile") else "已保存的班组"
    teams = "、".join(f"{team['name']}（{team['start']['name']}）" for team in profile["teams"])
    st.caption(f"{resources} · {teams}")
    left, right = st.columns(2)
    enabled = stage in {"later", "alert", "current"}
    if left.button("查看最新建议" if ready else "预览巡检方案", type="primary", disabled=not enabled, key="watch_plan"):
        try:
            proposed = draft or plan_from_forecast(catalog, ranking, trees, profile, snapshot, bool(demo))
        except (requests.RequestException, ValueError, TypeError):
            st.session_state.dispatch_access["failed"] = True
            st.error("当前预报暂不完整，未能生成任务。")
        else:
            open_result(plan if plan and proposed["id"] == plan["id"] else proposed)
    if demo:
        if right.button("退出演练，恢复在线监测", key="exit_watch_exercise"):
            st.session_state.pop("demo_started", None)
            st.rerun()
    else:
        if right.button("修改班组与阵风触发值", key="watch_settings"):
            st.session_state.screen_next = DESK
            st.rerun()

    if snapshot:
        left, right = st.columns(2)
        left.metric("受影响路段", f"{len(snapshot['affected']):,}")
        right.metric("范围内峰值阵风", "—" if snapshot["peak"] is None else f"{snapshot['peak']:.1f} m/s")
        if snapshot["checked"]:
            hint = "可查看 15 分钟插值走势" if snapshot["has_trend"] else "当前显示小时预报"
            st.caption(f"Open-Meteo · 获取 {snapshot['checked']:%m-%d %H:%M}（北京时间） · 每分钟检查 · {hint}")
        elif demo:
            st.caption("演练场景 · 受影响区域和任务进度在地图上分别显示。")
    if not demo:
        home_actions()
    st.subheader("影响范围与巡检进度")
    show_watch_map(snapshot, plan, draft, st.session_state.get("map_overlay"))
    if snapshot and snapshot["has_trend"]:
        with st.expander("15 分钟阵风趋势"):
            show_wind_chart(snapshot["cells"], snapshot["trigger"], trend=True, demo=bool(demo))
    with st.expander("导入地图图层"):
        st.caption("可叠加 WGS84 格式的道路、学校和管养区。")
        layer = st.file_uploader("选择 GeoJSON 或 KML", type=["geojson", "json", "kml"],
                                 key="watch_overlay_file", max_upload_size=6)
        add, clear = st.columns(2)
        if add.button("叠加图层", disabled=not layer):
            try:
                st.session_state.map_overlay = layer_geometry(layer.getvalue(), layer.name)
            except (ValueError, ParseError, UnicodeError) as error:
                st.error(str(error))
            else:
                st.rerun()
        if clear.button("移除导入图层", disabled=not st.session_state.get("map_overlay")):
            st.session_state.pop("map_overlay", None)
            st.rerun()


def dispatch_board(catalog, ranking, trees, places):
    st.title("安排巡检")
    st.caption("调整班组资源，保存后用于每一次自动建议。系统根据预报和触发值圈定覆盖路段。")
    threshold = st.number_input("阵风触发值（m/s）", 5.0, 40.0, saved_input("cfg_trigger", 13.9), 0.5, key="cfg_trigger", width=320)
    st.subheader("班组资源")
    teams, maximum, back = team_inputs(places)
    trained = {"teams": teams, "maximum": maximum, "back": back, "threshold": float(threshold)}
    invalid = [crew_label(team) for team in teams if not team["name"] or not team["start"]]

    def validate():
        if invalid:
            st.session_state.dispatch_access["failed"] = True
            st.error("请填写名称和出发地 · " + "、".join(invalid))
        return not invalid

    save, generate = st.columns(2)
    if save.button("保存班组与监测设置", width="stretch"):
        if validate():
            ledger().update_profile(st.session_state.workspace, trained)
            st.session_state.settings_saved = True
            st.rerun()
    if st.session_state.pop("settings_saved", False):
        st.success("已保存。后续自动建议将使用这些班组的出发地、工时和速度。")
    if generate.button("保存并生成当前方案", type="primary", width="stretch"):
        if validate():
            st.session_state.dispatch_access["failed"] = True
            ledger().update_profile(st.session_state.workspace, trained)
            try:
                with st.spinner("正在按阵风覆盖和班组工时计算…"):
                    snapshot = collect_forecast(town_roads(), now_beijing(), MONITOR_HOURS, threshold)
                    plan = plan_from_forecast(catalog, ranking, trees, trained, snapshot)
            except (requests.RequestException, ValueError, TypeError):
                st.error("暂时无法获取可用的在线预报。已保存班组，下次连接恢复后可继续。")
            else:
                open_result(plan)
    with st.expander("气象来源备用 · 按正式预警生成"):
        st.caption("用于来源明确、适用于丰台全区的正式公告。按公告时间运行应急排程。")
        weather, errors = notice_inputs()
        if st.button("按公告生成任务"):
            st.session_state.dispatch_access["failed"] = True
            if validate() and not errors:
                plan = run_plan(catalog, ranking, trees, False, now_beijing(), weather, "丰台｜正式公告", teams, maximum, back)
                ledger().update_profile(st.session_state.workspace, trained)
                open_result(plan)
            for error in errors:
                st.error(error)


def show_history_page(catalog, ranking, trees, places):
    st.title("历史推演")
    st.caption("用历史调度时点之前的证据重跑分配，比较不同班组和工时可以覆盖哪些路段。")
    if st.button("运行 2024 年 5 月大风案例", type="primary"):
        load_history_case(catalog, ranking, trees, places)
    st.subheader("历史巡检与维修台账")
    st.caption("至少包含路段ID（或可唯一定位的道路名）、记录时间和检查结论。填写树号可生成单株复查事项。")
    template = "路段ID,道路名称,树号,记录时间,检查结论,检查事项,纬度,经度\r\n"
    a, b = st.columns([2, 1])
    upload = a.file_uploader("导入 CSV 或 Excel", type=["csv", "xlsx"], key="inspection_history", max_upload_size=15)
    b.download_button("下载历史台账模板", template.encode("utf-8-sig"), "丰台历史巡检模板.csv", "text/csv")
    if b.button("校验并保存台账", disabled=not upload):
        try:
            imported, unresolved = import_records(upload.getvalue(), upload.name, catalog["segments"], now_beijing())
            ledger().store(st.session_state.workspace, imported)
        except (ValueError, UnicodeError, BadZipFile, OSError, ParseError, KeyError, TypeError) as error:
            st.error(f"台账未导入。{error}")
        else:
            st.session_state.history_import_summary = len(imported), unresolved
    if summary := st.session_state.get("history_import_summary"):
        count, missing = summary
        st.write(f"本次保存 {count:,} 条台账 · {len(missing):,} 条路段匹配或字段待核对")
        if missing:
            st.dataframe(missing, hide_index=True)
    archived = [row for row in ledger().records(st.session_state.workspace) if row.get("source") in ("导入台账", "历史处置")]
    if archived:
        pending = status_observations(archived)
        totals = {}
        for row in archived:
            if not row["road_id"]:
                continue
            volume = totals.setdefault(row["road_id"], [row["road"], 0, 0])
            volume[1] += 1
            volume[2] += row["status"] != "正常"
        st.write(f"**历史线索**　累计 {len(archived):,} 条 · {len(totals):,} 段已定位 · {len(pending):,} 段仍需确认")
        if unlocated := sum(not row["road_id"] for row in archived):
            st.caption(f"{unlocated:,} 条历史处置仅计入汇总，补齐可唯一对应的路段后可进行定位分析。")
        if any(row["source"] == "历史处置" for row in archived):
            st.caption("应急备案按备案日期计入历史线索。已处置记录保留用于复盘。")
        busiest = sorted(totals.values(), key=lambda item: (-item[2], -item[1], item[0]))[:8]
        st.dataframe([{"道路": name, "历史记录": all_rows, "异常或复查记录": concern}
                      for name, all_rows, concern in busiest], hide_index=True)
    st.subheader("按预警与资源推演")
    at, weather, provided, errors = historical_inputs(catalog["warnings"])
    profile = operator_profile(places)
    choices = ["本案例原班组", "当前调度班组", "自定义本次资源"]
    option = st.selectbox("推演用的班组资源", choices,
                          index=saved_index("cfg_history_resources", choices, choices[0 if profile.get("default_profile") else 1]),
                          key="cfg_history_resources")
    if option == "自定义本次资源":
        count = st.slider("班组数", 1, 6, saved_input("cfg_history_teams", 2), key="cfg_history_teams")
        minutes = st.slider("每组可用工时（分钟）", 15, 360, saved_input("cfg_history_minutes", 180), 15, key="cfg_history_minutes")
        known = list(places)
        bases = [st.selectbox(f"班组 {i + 1} 出发地", known,
                              saved_index(f"cfg_history_base_{i}", known, CASE_PLACES[i % len(CASE_PLACES)]),
                              format_func=lambda key: places[key]["name"], key=f"cfg_history_base_{i}") for i in range(count)]
        resources = {"teams": [{"id": f"team_{i + 1}", "name": f"巡检组 {i + 1}", "speed": 25, "minutes": minutes, "start": places[key]}
                                for i, key in enumerate(bases)], "maximum": 30, "back": True}
    elif option == "当前调度班组":
        resources = profile
    else:
        resources = {"teams": exercise_teams(places), "maximum": 30, "back": True}
    use = st.checkbox("将历史台账纳入优先级", value=saved_input("cfg_history_use", bool(archived)), disabled=bool(provided),
                      key="cfg_history_use") and not provided
    if provided:
        st.caption("已选择预先计算的排序 CSV，本次使用其排序值。")
    elif use:
        eligible = sum(row["source"] == "导入台账" and row["time"] <= weather["evidence_at"].isoformat(timespec="seconds") for row in archived)
        st.caption(f"该预警发布时已有 {eligible:,} 条导入记录可用。结果会在复盘证据中展示。")
        use = eligible > 0
    if st.button("生成历史推演任务", type="primary"):
        st.session_state.dispatch_access["failed"] = True
        if errors:
            for error in errors:
                st.error(error)
            return
        try:
            plan = run_plan(catalog, ranking, trees, True, at, weather, "丰台｜历史预警范围",
                            resources["teams"], resources["maximum"], resources["back"], provided, use_history=use)
        except (UnicodeError, ValueError) as error:
            st.error(str(error))
        else:
            standard, _ = allocate(plan["ranked"], exercise_teams(places), resources["maximum"], None, resources["back"])
            plan["resource_comparison"] = standard
            open_result(plan)


OVERVIEW, WIND, COMPARE, STATIONS = "计划总览", "风况与风险", "路线对照", "逐站明细"
TIMELINE, REVIEW, PHONE = "时间轴", "风后复盘", "手机接单"
VIEW_BASIS, VIEW_FIELD, VIEW_REVIEW = "本轮派单依据", "现场证据", "历史对照"


def open_crew_view(view, crew_id, mode=None):
    st.session_state.result_view = view
    st.session_state.result_crew = crew_id
    if mode:
        plan_id = st.session_state.plan["id"]
        st.session_state[f"route_mode_{plan_id}_{crew_id}"] = mode


def use_route(plan, preview, baseline):
    if issue_blocker(plan, st.session_state.dispatch_access):
        return
    revised = adopt_route(plan, preview)
    revised["route_baselines"] = {**plan.get("route_baselines", {}), preview["id"]: baseline}
    publish_plan(revised)


def active_crew(plan):
    crews = {crew["id"]: crew for crew in plan["crews"]}
    return crews[st.selectbox("选择班组", list(crews), format_func=lambda key: crew_label(crews[key]),
                              key="result_crew")]


def percent(value):
    return f"{value:.1f}%" if value is not None else "—"


def route_names(crew):
    return " → ".join(stop["road"]["map_name"] for stop in crew["stops"])


def show_route(plan, crew, key, color="#386151"):
    if crew["stops"]:
        route = route_for(crew, plan["return_to_base"])
        map_widget(key=key, data={
            "readonly": True, "selected": crew["start"], "route": route, "numbered": True, "color": color,
            "segments": [stop["road"]["geometry"] for stop in crew["stops"]],
        })
        st.caption(f"从 {crew['start']['name']} 出发" + ("，最后返回出发点。" if plan["return_to_base"] else "。"))
        st.write(route_names(crew))
    else:
        st.info("本方案暂未安排停靠点。")


def show_coverage(plan):
    stats = coverage(plan["ranked"], plan["crews"])
    columns = st.columns(4)
    columns[0].metric("总体计划覆盖率", percent(stats["overall_coverage"]))
    columns[1].metric("优先任务覆盖率", percent(stats["primary_coverage"]))
    scope_label = "达标" if "trigger" in plan["weather"] else "入列"
    columns[2].metric(f"已排 / {scope_label}", f"{stats['count']} / {stats['ranked_total']:,}")
    columns[3].metric("计划工时占用率", percent(stats["utilization"]))
    if stats["primary_level"]:
        primary_note = (f"优先任务按 {stats['primary_level']} 档计算，已排 {stats['primary_covered']} / "
                        f"{stats['primary_total']}。")
    else:
        primary_note = "本轮没有“优先”或 P1 档路段，优先任务覆盖率不适用。"
    st.caption(f"{primary_note} 总体计划覆盖率为本轮已排路段占全部入列路段的比例。")
    if stats["tiers"]:
        st.caption("分档覆盖 · " + " · ".join(
            f"**{tier['level']}** {tier['covered']}/{tier['total']}（{percent(tier['coverage'])}）"
            for tier in stats["tiers"]))
    st.write(f"本批已排 **{stats['count']} 段** · 待排 **{stats['ranked_total'] - stats['count']} 段** · "
             f"班组工时合计 **{stats['used']} / {stats['available']} 分钟**")


def show_first_checks(plan):
    assigned = {stop["id"]: (crew, index, stop) for crew in plan["crews"]
                for index, stop in enumerate(crew["stops"], 1)}
    top = [assigned[task["id"]] for task in plan["ranked"] if task["id"] in assigned][:3]
    if not top:
        return
    st.subheader("本批优先检查")
    cards = []
    for crew, index, stop in top:
        road = stop["road"]
        eta = visit_time(plan, stop["arrival"])
        detail = road.get("range") or f"经度 {road['lng']:.5f}，纬度 {road['lat']:.5f}"
        focus = stop.get("focus") or stop["level"]
        label = f"{crew['name']} · 第 {index} 站"
        cards.append(f'<article class="priority-road"><p class="priority-meta">{escape(label)}</p>'
                     f'<h3>{escape(road["map_name"])}</h3><p class="priority-location">{escape(detail)}</p>'
                     f'<p class="priority-eta"><span>预计到达</span> <strong>{escape(eta)}</strong>'
                     f'<span> · 检查 {stop["inspection"]} 分钟</span></p>'
                     f'<p class="priority-focus">{escape(focus)}</p><p>{escape(stop["checks"][0])}</p></article>')
    st.html(f'<div class="priority-roads">{"".join(cards)}</div>')


def show_wind_chart(cells, trigger, trend=False, demo=False):
    if trend:
        st.caption("演练的 15 分钟模拟走势。" if demo else
                   "北京的 15 分钟曲线由小时预报插值得到。派单仍按原始阵风窗口保守计算。")
    series = "trend" if trend else "intervals"
    hours = {}
    for cell in cells:
        for end, gust in cell.get(series, ()):
            hours.setdefault(end, []).append(gust)
    rows = [{"时段结束": end.strftime("%m-%d %H:%M"), "最高阵风": max(gusts), "最低阵风": min(gusts),
             "有数据的格点": len(gusts)} for end, gusts in sorted(hours.items())]
    if not rows:
        return
    labels = [row["时段结束"] for row in rows]
    tooltips = [{"field": "时段结束", "type": "ordinal", "title": "北京时间"},
                {"field": "最高阵风", "type": "quantitative", "format": ".1f"},
                {"field": "最低阵风", "type": "quantitative", "format": ".1f"},
                {"field": "有数据的格点", "type": "quantitative"}]
    x_axis = {"field": "时段结束", "type": "ordinal", "sort": labels,
              "axis": {"values": labels[::max(1, len(labels) // 6)], "labelAngle": 0, "title": "北京时间"}}
    y_axis = {"field": "最高阵风", "type": "quantitative", "title": "阵风（m/s）"}
    spec = {"height": 250, "background": "#18363c", "padding": {"top": 10, "left": 10, "bottom": 10, "right": 10},
            "config": {"view": {"stroke": None}, "axis": {"labelColor": "#d8ebe6", "titleColor": "#d8ebe6",
                       "domainColor": "#628179", "tickColor": "#628179", "gridColor": "#365951"}}, "layer": [
        {"mark": {"type": "area", "color": "#66b8a2", "opacity": .33},
         "encoding": {"x": x_axis, "y": y_axis, "y2": {"field": "最低阵风"}}},
        {"mark": {"type": "line", "color": "#9cede0", "point": not trend},
         "encoding": {"x": x_axis, "y": y_axis, "tooltip": tooltips}},
        {"data": {"values": [{"触发值": trigger}]}, "mark": {"type": "rule", "color": "#efb379", "strokeDash": [6, 5]},
         "encoding": {"y": {"field": "触发值", "type": "quantitative"}}},
    ]}
    st.vega_lite_chart(rows, spec, width="stretch", theme=None)
    st.caption(f"青色线为该时段格点最高阵风，色带为有数据格点的高低范围，琥珀色虚线为 {trigger:g} m/s 触发值。")


def show_wind_risk(plan):
    weather = plan["weather"]
    st.subheader("风况与风险")
    cells = [cell for cell in weather.get("samples", []) if cell.get("road_count")]
    if cells:
        cols = st.columns(3)
        cols[0].metric("预计达标路段", f"{len(plan['ranked']):,}")
        cols[1].metric("预报不完整路段", f"{weather['uncertain_roads']:,}")
        cols[2].metric("已知最早达标时段", weather["first_wind"].strftime("%m-%d %H:%M") if weather["first_wind"] else "未见达标")
        st.write(f"**逐小时阵风 · 未来 {weather['hours']} 小时**")
        show_wind_chart(cells, weather["trigger"])
        points = []
        rows = []
        for cell in cells:
            earliest = cell["first_wind"]
            state = "预报不完整" if cell["missing_hours"] else "预计达标" if earliest else "未见达标"
            peak = f"{cell['gust']:.1f} m/s" if cell["gust"] is not None else "缺测"
            label = f"{cell['sample_road']}附近 · {state} · {peak}"
            tone = "missing" if cell["missing_hours"] else "active" if earliest else "quiet"
            points.append({"lat": cell["lat"], "lng": cell["lng"], "label": label, "tone": tone})
            rows.append({"格点代表路段": cell["sample_road"], "匹配路段数": cell["road_count"], "状态": state,
                         "已知峰值": peak, "最早时段起点": earliest.strftime("%m-%d %H:%M") if earliest else "—",
                         "达标小时区间": cell["hit_hours"], "缺测小时区间": cell["missing_hours"]})
        with st.expander("查看预报格点和覆盖路段"):
            map_widget(key=f"weather_{plan['id']}", data={"readonly": True, "forecast": points, "selected": points[0]})
            st.dataframe(rows, hide_index=True, width="stretch")
        st.caption("地图点位是预报格点中心。阵风值表示一个小时区间内的最大值，不能精确到某一分钟。"
                   "系统优先查较早达标、达标小时较多且有现场或历史风险证据的路段。")
    else:
        st.write(f"**{weather['title']}** · {weather['source']}")
        st.caption("本轮使用公告或历史记录所载的区域天气信息。")
    if plan["ranked"]:
        st.write("**优先巡检路段**")
        assigned = {task["id"] for crew in plan["crews"] for task in crew["stops"]}
        st.dataframe([{"路段": task["road"]["map_name"], "巡检优先级": task["level"],
                       "峰值阵风（m/s）": task["gust"], "主要检查事项": task["checks"][0],
                       "安排": "已排" if task["id"] in assigned else "候补"}
                      for task in plan["ranked"][:12]], hide_index=True, width="stretch")
        st.caption("这里显示排序前 12 段。完整清单在「计划总览」的候补路段中。")


def show_route_comparison(plan, blocked):
    st.subheader("比较访问顺序")
    active = active_crew(plan)
    crew_id = active["id"]
    ref = plan.get("route_baselines", {}).get(crew_id, active)
    crews = [ref if crew["id"] == crew_id else crew for crew in plan["crews"]]
    back = plan["return_to_base"]
    adjusted = reorder_crew(ref, back)
    candidates = supplemental_routes(adjusted, plan["ranked"], crews, plan["maximum"], back)
    variants = {"原方案": ref, "仅调整顺序": adjusted}
    option = None
    if candidates:
        keys = list(candidates)
        sample = "42725520"
        default = keys.index(sample) if plan.get("case") and crew_id == "team_1" and sample in candidates else 0
        option = st.selectbox("补入哪条最高优先级路段", keys, index=default,
                              format_func=lambda key: (
                                  f"{candidates[key]['task']['road']['map_name']} · "
                                  f"{minutes_used(candidates[key]['crew'])} 分钟"
                              ), key=f"route_candidate_{plan['id']}_{crew_id}")
        variants["调整后补一段"] = candidates[option]["crew"]
    saved = minutes_used(ref) - minutes_used(adjusted)
    if saved:
        st.success(f"{active['name']}保留首站和原有任务，调整顺序预计节省 {saved} 分钟。")
    else:
        st.caption("当前路线在保留首站、只调整同级路段的条件下，未找到更短的访问顺序。")
    if len(crews) > 1:
        st.caption("表格和地图只调整所选班组，其他班组沿用已排任务。")
    summary = []
    for label, variant in variants.items():
        scenario_crews = [variant if crew["id"] == crew_id else crew for crew in crews]
        stats = coverage(plan["ranked"], scenario_crews)
        tier = stats["level"] or "最高级"
        summary.append({"方案": label, f"{active['name']}用时": f"{minutes_used(variant)} 分钟",
                        "总体已排 / 达标": f"{stats['count']} / {stats['ranked_total']}（{percent(stats['overall_coverage'])}）",
                        f"{tier} 已排 / 总数": f"{stats['covered']} / {stats['total']}",
                        f"{tier} 计划覆盖率": percent(stats["coverage"]), f"{tier} 待排": stats["uncovered"],
                        "合计工时占用率": f"{stats['used']} / {stats['available']} 分钟（{percent(stats['utilization'])}）"})
    st.dataframe(summary, hide_index=True, width="stretch")
    preferred = 2 if option else 1 if saved else 0
    choice = st.radio("地图路线", list(variants), index=preferred, horizontal=True, key=f"route_map_{plan['id']}_{crew_id}")
    preview = variants[choice]
    version = route_snapshot_key([preview])
    show_route(plan, preview, f"compare_{plan['id']}_{crew_id}_{choice}_{option or 'none'}_{version}",
               "#a45a43" if choice == "原方案" else "#1e6e64")
    if choice == "调整后补一段":
        added = candidates[option]["task"]["road"]
        st.caption(f"补入路段 · {added['map_name']} · {added['range'] or ''}")
    if not candidates:
        st.caption("当前班组工时和本批上限内，未找到可以补入的最高优先级路段。")
    st.caption("用时按各站间直线距离 × 1.45、班组速度、现场检查和所选返程估算。")
    current_ids = [task["id"] for task in active["stops"]]
    preview_ids = [task["id"] for task in preview["stops"]]
    if current_ids == preview_ids:
        st.caption("此方案已在本班组任务单中生效。")
    elif choice != "原方案" and set(current_ids).issubset(preview_ids):
        st.button("采用此路线并更新任务单", type="primary", key=f"adopt_{crew_id}", disabled=blocked,
                  on_click=use_route, args=(plan, preview, ref))
    elif choice != "原方案":
        st.caption("班组已有已下发任务，此预览不会覆盖现行任务单。")


def show_stop_details(plan):
    st.subheader("路线与逐站检查")
    crew = active_crew(plan)
    if not crew["stops"]:
        st.info("本班组暂无已排路段。")
        return
    mode = st.radio("路线画法", ["访问顺序", "机动车沿路网", "步行沿路网"], horizontal=True,
                    key=f"route_mode_{plan['id']}_{crew['id']}")
    if mode == "访问顺序":
        show_route(plan, crew, f"detail_{plan['id']}_{crew['id']}_{route_snapshot_key([crew])}")
    else:
        points = tuple((point["lat"], point["lng"]) for point in route_for(crew, plan["return_to_base"]))
        with st.spinner("正在沿道路查找各站之间的连接…"):
            legs = network_legs(points, mode == "步行沿路网")
        show_network(plan, crew, mode, legs, map_widget)
    stops = {stop["id"]: stop for stop in crew["stops"]}
    names = {stop["id"]: f"{index}. {stop['road']['map_name']}" for index, stop in enumerate(crew["stops"], 1)}
    key = st.selectbox("查看哪一站", list(stops), format_func=names.__getitem__, key=f"stop_{plan['id']}_{crew['id']}")
    stop = stops[key]
    road = stop["road"]
    st.markdown(f"### {road['map_name']} · {stop['level']}")
    st.caption(f"{road['range'] or ''} · {road['lng']:.5f}°E，{road['lat']:.5f}°N")
    st.markdown("#### 哪个班组去")
    arrival = visit_time(plan, stop["arrival"])
    st.write(f"{crew['name']} · 从 {crew['start']['name']} 出发 · 预计 {arrival} 抵达 · 检查 {stop['inspection']} 分钟")
    st.markdown("#### 到场看什么")
    st.write("\n".join(f"- {check}" for check in stop["checks"]))


def show_stop_evidence(stop, filings):
    st.markdown("#### 为什么选这段路")
    rows = []
    for source in ("气象预报", "历史工单", "历史巡检", "现场回执", "街景树点", "周边设施"):
        evidence = stop["sources"].get(source)
        if evidence:
            details = escape("；".join(text for text, _ in evidence))
            actions = escape(" ".join(dict.fromkeys(use for _, use in evidence)))
            rows.append(f'<div class="road-evidence-row"><dt>{source}</dt><dd><strong>{details}</strong><p>{actions}</p></dd></div>')
    if rows:
        st.html(f'<dl class="road-evidence">{"".join(rows)}</dl>')
    else:
        st.caption("可用路段证据有限，现场确认是否有行道树和可见异常。")
    if stop["filings"]:
        for ref in stop["filings"]:
            item = filings[ref]
            if str(item.get("reference") or "").startswith("https://"):
                st.markdown(f"[备案 {ref} · {item.get('location') or '原公告'}]({item['reference']})")


def dispatch_download(render_file, plan, crew, access):
    # Download generation runs when requested, including from a tab opened before the window closed.
    if reason := issue_blocker(plan, access):
        raise ValueError(reason)
    data = render_file(plan, crew)
    if reason := issue_blocker(plan, access):
        raise ValueError(reason)
    return data


@st.fragment(run_every="15s")
def watch_wind_window(plan, access):
    if issue_blocker(plan, access):
        st.rerun()


def show_roster(plan, blocked):
    show_first_checks(plan)
    st.subheader("各班组任务单")
    st.caption("任务单含线路示意和逐站检查卡。下载后可在手机上打开，也可打印或保存为 PDF。")
    access = st.session_state.dispatch_access
    for i, crew in enumerate(plan["crews"]):
        if i % 2 == 0:
            pair = st.columns(2)
        with pair[i % 2].container(border=True):
            st.markdown(f"### {escape(crew_label(crew))}")
            st.write(f"{crew['start']['name']}出发 · {len(crew['stops'])} 段 · {minutes_used(crew)} / {crew['budget']} 分钟")
            if crew["id"] in plan.get("route_baselines", {}):
                st.caption("已采用调整后的路线")
            if crew["stops"]:
                first = crew["stops"][0]
                st.caption(f"首站 {first['road']['map_name']} · 预计 {visit_time(plan, first['arrival'])} 抵达")
            st.download_button(f"下载{crew['name']}任务单", data=partial(dispatch_download, crew_sheet, plan, crew, access),
                               file_name=f"{crew['id']}-{plan['id']}-巡检任务单.html", mime="text/html",
                               key=f"sheet_{crew['id']}", type="primary", on_click="ignore", disabled=blocked, width="stretch")
            st.button("查看逐站明细", key=f"detail_button_{crew['id']}", width="stretch", disabled=not crew["stops"],
                      on_click=open_crew_view, args=(STATIONS, crew["id"]))
            if crew["stops"]:
                tools = st.columns(2)
                tools[0].button("按路网核算", key=f"network_cost_{crew['id']}", on_click=open_crew_view,
                                args=(STATIONS, crew["id"], "机动车沿路网"), width="stretch")
                tools[1].button("手机接单与进度", key=f"phone_{crew['id']}", on_click=open_crew_view,
                                args=(PHONE, crew["id"]), width="stretch")
                st.download_button("下载班组交接 JSON", data=partial(dispatch_download, crew_package, plan, crew, access),
                                   file_name=f"{crew['id']}-{plan['id']}-班组交接.json", mime="application/json",
                                   key=f"package_{crew['id']}", on_click="ignore", disabled=blocked,
                                   help="在另一设备的现场回执页打开")
    with st.expander("筛选范围、候补路段与排序依据", key="candidate_list", on_change="rerun") as panel:
        st.caption(f"范围内 {plan['count']:,} 段 · 进入优先序列 {len(plan['ranked']):,} 段 · 候补 {len(plan['unassigned']):,} 段")
        if panel.open:
            assigned = {item["id"]: crew["name"] for crew in plan["crews"] for item in crew["stops"]}
            reasons = {item["id"]: item["reason"] for item in plan["unassigned"]}
            if plan["ranked"]:
                st.dataframe([{"路段": row["road"]["map_name"], "ID": row["id"], "优先分": row["score"],
                               "等级": row["level"], "依据": " · ".join(row["evidence"]),
                               "安排": assigned.get(row["id"]) or reasons.get(row["id"], "候补")}
                              for row in plan["ranked"]], hide_index=True, width="stretch")
    st.caption(f"本轮可用路网共关联 {plan['evidence_count']} 宗已公开倒折工单。街景树点属于待核线索。")
    st.button("去登记现场回执", on_click=set_screen, args=(FIELD,), disabled=not plan["assigned"])


def show_result(plan):
    mode = ("模拟演练" if plan.get("simulated") else HISTORY if plan["historical"]
            else "应急响应" if plan.get("emergency") else LIVE)
    st.title("班组任务单")
    st.caption(mode)
    weather = plan["weather"]
    st.write(f"**{plan['area']} · {weather['title']}**")
    details = [f"调度 {clock(plan)}", plan["score_source"]]
    if weather.get("max_gust_mps") is not None:
        details.append(f"范围内预报峰值 {weather['max_gust_mps']:.1f} m/s")
    if weather.get("fetched"):
        details.append(f"获取 {weather['fetched']:%m-%d %H:%M} · {len(weather['samples'])} 个预报格点")
    if weather.get("first_wind"):
        details.append("风前窗口已结束 · 应急响应排程" if plan.get("emergency")
                       else f"预计风前窗口至 {weather['first_wind']:%m-%d %H:%M}")
    st.caption(" · ".join(details))
    access = st.session_state.dispatch_access
    reason = issue_blocker(plan, access)
    if reason:
        st.warning(reason)
    elif plan.get("emergency"):
        cause = (f"预报显示当前小时可达到 {weather['trigger']:g} m/s 的调度触发值。" if "trigger" in weather
                 else "录入的预警影响时段已开始。")
        st.warning(f"{cause}任务按各班组可用工时安排。{EMERGENCY_NOTE}")
        st.caption(f"[北京市大风预警防御指引]({WIND_GUIDANCE})")
        if weather.get("end"):
            watch_wind_window(plan, access)
    elif not plan["historical"] and not plan.get("simulated") and weather.get("first_wind"):
        watch_wind_window(plan, access)
    if weather.get("uncertain_roads"):
        st.warning(f"{weather['uncertain_roads']:,} 段路的预报小时不完整，已排除自动派单。可核对正式预警后重新筛查。")
    if not plan["ranked"] and not weather.get("uncertain_roads"):
        st.info("本范围内尚未发现达到触发值的路段。" if "trigger" in weather else "这个范围没有符合本次历史条件的排序记录。")
    elif plan["ranked"] and not plan["assigned"] and not reason:
        st.warning("当前工时与出发地条件下没有排入的任务。可调整班组工时与出发地，或按现场条件重新安排。")
    if plan["window"] is not None:
        if plan.get("emergency"):
            st.caption("预计到达时间以现场确认后的出发时刻为起点。")
        else:
            st.caption(f"风前窗口约 {plan['window']} 分钟。各班组按这个窗口和自身可用工时中较短的一项排程。")
    edit, evidence = st.columns(2)
    origin = HISTORY if plan["historical"] else DESK
    edit.button("修改推演条件" if plan["historical"] else "修改班组配置", on_click=set_screen, args=(origin,))
    evidence.button("查看本轮证据", on_click=set_screen, args=(EVIDENCE,))
    view = st.radio("任务单视图", [OVERVIEW, STATIONS, PHONE],
                    horizontal=True, key="result_view", label_visibility="collapsed")
    if view == STATIONS:
        show_stop_details(plan)
    elif view == PHONE:
        show_phone_dispatch(plan)
    else:
        show_roster(plan, blocked=bool(reason))
        with st.expander("计划覆盖率和工时"):
            show_coverage(plan)


@st.fragment(run_every="5s")
def show_synced_progress(token, crew):
    entry = crew_exchange().read(token)
    if not entry:
        st.caption("这个接单码已经失效。")
        return
    _, progress = entry
    total = len(crew["stops"])
    st.progress(len(progress) / total, text=f"现场已回传 {len(progress)} / {total} 段")
    st.dataframe([{"路段": stop["road"]["map_name"],
                   "状态": progress.get(stop["id"], {}).get("status", "待回传"),
                   "回传时刻": progress.get(stop["id"], {}).get("time", "—").replace("T", " "),
                   "照片数": progress.get(stop["id"], {}).get("photo_count", 0)}
                  for stop in crew["stops"]], hide_index=True, width="stretch")


def create_crew_link(plan, crew):
    if reason := issue_blocker(plan, st.session_state.dispatch_access):
        st.session_state.crew_link_error = reason
        return
    try:
        token = crew_exchange().create(crew_package(plan, crew), st.session_state.workspace)
    except ValueError as error:
        st.session_state.crew_link_error = str(error)
    else:
        st.session_state.crew_links[plan["id"], crew["id"]] = token


def revoke_crew_link(key):
    token = st.session_state.crew_links.pop(key, None)
    if token:
        crew_exchange().revoke(token)


def show_phone_dispatch(plan):
    st.subheader("手机接单")
    crew = active_crew(plan)
    if not crew["stops"]:
        st.info("本班组暂无可下发的任务。")
        return
    access = st.session_state.dispatch_access
    links = st.session_state.crew_links
    key = plan["id"], crew["id"]
    token = links.get(key)
    exchange = crew_exchange()
    entry = exchange.read(token) if token else None
    if error := st.session_state.pop("crew_link_error", None):
        st.error(error)
    if not entry:
        st.write(f"{crew_label(crew)} · {len(crew['stops'])} 段")
        st.button("生成本班组接单码", disabled=bool(issue_blocker(plan, access)), type="primary",
                  on_click=create_crew_link, args=(plan, crew))
    else:
        url = os.environ.get("PATROL_PUBLIC_URL", PUBLIC_APP) + "?" + urlencode({"crew": token})
        a, b = st.columns([1, 2], vertical_alignment="center")
        a.image(qr_image(url), width=190)
        b.write(f"**{crew_label(crew)}**")
        b.link_button("打开手机接单页", url)
        with b.expander("复制接单链接"):
            st.code(url, language=None)
        b.button("撤销此接单码", on_click=revoke_crew_link, args=(key,))
        st.caption(f"接单码仅对应此班组，有效期 {LINK_HOURS} 小时。持码者可查看任务和提交状态，请只发给对应班组。")
        show_synced_progress(token, crew)
    st.caption("状态和照片随回执同步到调度工作区，在「复盘证据」查看。")


def save_field(plan, road_id, road, crew, status, tree_id, location, note, photos, keep_photos, token=None):
    records = st.session_state.field_records.setdefault(plan["id"], {})
    key = road_id, tree_id
    previous = records.get(key, {})
    if len(photos) > 3:
        raise ValueError("每条回执最多保留 3 张照片。")
    assets = [] if photos or not keep_photos else previous.get("photos", [])
    for photo in photos:
        content = photo.getvalue()
        assets.append((photo_type(photo.name, content), content))
    existing = sum(len(data) for plan_records in st.session_state.field_records.values()
                   for old in plan_records.values() if old is not previous for _, data in old["photos"])
    if existing + sum(len(data) for _, data in assets) > 80 * 1024 * 1024:
        raise ValueError("当前会话照片已达上限。下载归档后可从新会话继续。")
    timestamp = datetime.now(BEIJING).replace(tzinfo=None, microsecond=0).isoformat(timespec="seconds")
    row = {"road_id": road_id, "road": road, "crew": crew, "status": status, "tree_id": tree_id,
           "location": location.strip(), "note": note.strip(), "time": timestamp, "photos": assets}
    scope = crew_exchange().report_owner(token, road_id) if token else st.session_state.workspace
    skipped = False
    if scope and not plan["historical"] and not plan.get("simulated") and not plan.get("offline"):
        skipped = not ledger().store_field(scope, plan, row)
    records[key] = row
    return row, skipped


def show_receipt_form(plan, crew, stop, token=None, remote_status=None):
    road_id, road = stop["id"], stop["road"]["map_name"]
    records = st.session_state.field_records.get(plan["id"], {})
    saved = max((row for row in records.values() if row["road_id"] == road_id), key=lambda row: row["time"], default={})
    if saved:
        st.success(f"最近登记 · {saved['status']} · {saved['time'].replace('T', ' ')} · {len(saved['photos'])} 张照片")
    elif remote_status:
        st.caption(f"本班组已回传 · {remote_status['status']} · {remote_status['time'].replace('T', ' ')}")
    if warning := st.session_state.pop("receipt_storage_warning", None):
        st.warning(warning)
    initial_status = saved.get("status") or (remote_status or {}).get("status") or "正常"
    with st.form(f"feedback_{plan['id']}_{crew['id']}_{road_id}", clear_on_submit=False):
        status = st.radio("检查结论", RECENT_STATES, index=RECENT_STATES.index(initial_status), horizontal=True)
        tree_id = st.text_input("树号（如有）", value=saved.get("tree_id", ""), max_chars=80)
        location = st.text_input("现场位置", value=saved.get("location", ""), max_chars=150)
        note = st.text_area("现场说明", value=saved.get("note", ""), max_chars=1000,
                            placeholder="可登记异常部位、靠近的门牌和后续复查事项")
        photos = st.file_uploader("现场照片（最多 3 张，每张 4 MB）", type=["jpg", "jpeg", "png", "webp"],
                                  accept_multiple_files=True, max_upload_size=4)
        keep = st.checkbox("更正同一棵树的记录时保留已有照片", value=True) if saved.get("photos") else False
        submitted = st.form_submit_button("保存并回传" if token else "保存现场回执", type="primary")
    if submitted:
        try:
            row, skipped = save_field(plan, road_id, road, crew["name"], status, tree_id.strip(), location, note,
                                      photos or [], keep, token=token)
        except (ValueError, sqlite3.Error) as error:
            st.error(f"回执保存失败。{error}")
        else:
            if skipped:
                st.session_state.receipt_storage_warning = "工作区照片容量已满，文字回执已回传。请下载本机照片归档。"
            if token:
                count = 0 if skipped else len(row["photos"])
                exchange = crew_exchange()
                details = {"tree_id": row["tree_id"]} if hasattr(exchange, "reports") else {}
                st.session_state.phone_receipt_message = exchange.record(token, road_id, status, row["time"], count, **details)
            st.rerun()


def show_field_archive(plan):
    records = st.session_state.field_records.get(plan["id"], {})
    if records:
        st.download_button("下载本机回执备份（含照片）", data=partial(field_archive, plan, tuple(records.values())),
                           file_name=f"{plan['id']}-现场回执.zip", mime="application/zip", on_click="ignore")
        st.dataframe([{"道路": item["road"], "树号": item.get("tree_id") or "—", "状态": item["status"],
                       "照片": len(item["photos"]), "登记时间": item["time"].replace("T", " ")}
                      for item in records.values()], hide_index=True)


@st.fragment(run_every="15s")
def show_shared_evidence(plan):
    workspace = st.session_state.workspace
    records = [row for row in ledger().records(workspace) if row.get("source") == "现场回执"]
    if not records:
        st.info("现场人员回传后，结论、树号和照片会自动出现在这里。")
        return
    filters = ["全部已回传", "本轮任务"] if plan else ["全部已回传"]
    query = st.radio("查看范围", filters, horizontal=True, key="evidence_receipt_scope")
    current = [row for row in records if not plan or query == filters[0] or row["plan"] == plan["id"]]
    if not current:
        st.info("本轮任务暂无已同步的正式回执。")
        return
    st.dataframe([{"道路": row["road"], "树号": row.get("tree_id") or "—", "班组": row["crew"], "状态": row["status"],
                   "时间": row["time"].replace("T", " "), "照片": row.get("photo_count", 0)} for row in current],
                 hide_index=True, width="stretch")
    options = {row["id"]: row for row in current}
    selected = st.selectbox("打开现场证据", list(options), index=None, placeholder="选择一条回执",
                            format_func=lambda key: f"{options[key]['road']} · {options[key]['status']} · {options[key]['time'][5:16].replace('T', ' ')}")
    if selected:
        row = options[selected]
        st.write(" · ".join(filter(None, [row.get("location"), row.get("note")])) or "已记录检查结论。")
        for _, image in ledger().images(workspace, selected):
            st.image(image, width=260)
    if plan and query == "本轮任务":
        def export_evidence():
            rows = [{**row, "photos": ledger().images(workspace, row["id"])} for row in current]
            return field_archive(plan, rows)

        st.download_button("下载本轮证据备份", data=export_evidence, file_name=f"{plan['id']}-复盘证据.zip",
                           mime="application/zip", on_click="ignore")


def show_evidence_page(plan, catalog):
    st.title("复盘证据")
    st.caption("查派单依据、现场回执和历史检验。已同步的正式回执会自动进入下一轮排序。")
    choice = st.radio("证据类型", [VIEW_BASIS, VIEW_FIELD, VIEW_REVIEW], horizontal=True, key="evidence_view",
                      label_visibility="collapsed")
    if choice == VIEW_FIELD:
        show_shared_evidence(plan)
        if plan and (plan["historical"] or plan.get("simulated")):
            st.caption("本轮演练证据单独保留在当前会话。")
            show_field_archive(plan)
        st.caption("共享实例保留照片。本机浏览器另存近期文字证据，建议在复盘时导出照片备份。")
    elif not plan:
        st.info("先运行一次实时筛查或历史推演，这里会显示本轮的判断依据。")
        st.button("去监测预警", on_click=set_screen, args=(HOME,))
    elif choice == VIEW_REVIEW:
        if "resource_comparison" in plan:
            st.subheader("历史调度资源对照")
            st.caption("在同一预警、同一优先序列下，比对标准案例和所选班组。")
            rows = []
            for name, crews in [("两组各 180 分钟", plan["resource_comparison"]), ("所选班组", plan["crews"])]:
                stats = coverage(plan["ranked"], crews)
                rows.append({"配置": name, "已排路段": stats["count"], "优先任务已排": stats["primary_covered"],
                             "工时占用": f"{stats['used']} / {stats['available']} 分钟"})
            st.dataframe(rows, hide_index=True)
        show_backtest(plan, review_dataset(), catalog)
    else:
        basis = st.radio("派单依据视图", [WIND, TIMELINE, COMPARE], horizontal=True, key="evidence_basis")
        if basis == TIMELINE:
            show_timeline(plan, map_widget)
        elif basis == COMPARE:
            show_route_comparison(plan, blocked=bool(issue_blocker(plan, st.session_state.dispatch_access)))
            show_dispatch_brief(plan)
        else:
            show_wind_risk(plan)
            candidates = {row["id"]: row for row in plan["ranked"][:100]}
            if candidates:
                chosen = st.selectbox("核对道路的具体证据", list(candidates),
                                      format_func=lambda key: candidates[key]["road"]["map_name"],
                                      key=f"road_evidence_{plan['id']}")
                show_stop_evidence(candidates[chosen], catalog["filings"])


def show_mobile(token, segments):
    st.title("班组现场任务")
    message = st.session_state.pop("phone_receipt_message", None)
    if message is False:
        st.warning("回执已在当前会话保存，接单码已失效，无法同步状态。")
    entry = crew_exchange().read(token)
    if entry is None:
        st.warning("这个接单码已过期、被撤销或应用已重启。请使用调度员新生成的接单码或交接文件。")
        opened = st.session_state.get("mobile_opened")
        if opened and opened["token"] == token:
            show_field_archive(opened["plan"])
        st.link_button("返回巡检调度台", os.environ.get("PATROL_PUBLIC_URL", PUBLIC_APP))
        return
    data, progress = entry
    plan = parse_crew_package(data.encode("utf-8"), segments)
    if message is True:
        st.success("已回传至调度台的本轮演练进度。" if plan.get("simulated") or plan["historical"]
                   else "已回传至调度台的复盘证据页。")
    st.session_state.mobile_opened = {"token": token, "plan": plan}
    crew = plan["crews"][0]
    st.caption(f"{crew_label(crew)} · 已回传 {len(progress)} / {len(crew['stops'])} 段")
    if crew.get("start"):
        with st.expander("展开本班组路线图", expanded=True):
            route = route_for(crew, plan["return_to_base"])
            map_widget(key=f"phone_route_{plan['id']}", data={"readonly": True, "selected": crew["start"],
                       "route": route, "numbered": True, "segments": [item["road"]["geometry"] for item in crew["stops"]]})
            st.caption("按图中站号访问。打开该站地图可继续导航。")
    if plan.get("simulated") or plan["historical"]:
        st.info("当前任务用于演练。")
    elif plan.get("emergency"):
        st.warning(f"应急响应 · {EMERGENCY_NOTE}")
    stops = {stop["id"]: stop for stop in crew["stops"]}
    ids = list(stops)
    next_pending = next((key for key in ids if key not in progress), ids[0])
    picker = f"phone_stop_{plan['id']}"
    jump = st.session_state.pop("phone_next_stop", None)
    if jump in ids:
        st.session_state.pop(picker, None)
    index = ids.index(jump if jump in ids else next_pending)
    road_id = st.selectbox("巡检路段", ids, index=index, key=picker,
                           format_func=lambda key: stops[key]["road"]["map_name"] + (" · 已回传" if key in progress else ""))
    stop = stops[road_id]
    road = stop["road"]
    st.html(f'<article class="mobile-visit"><h2>{escape(road["map_name"])}</h2><p>{escape(road["range"] or "")}</p></article>')
    a, b = st.columns(2)
    a.link_button("打开点位地图", map_link(road["lat"], road["lng"]).replace("&amp;", "&"), width="stretch")
    b.button("去下一段待查路段", disabled=road_id == next_pending or len(progress) == len(ids), width="stretch",
             on_click=lambda: st.session_state.update(phone_next_stop=next_pending))
    timing = [f"预计到达 {stop['eta']}"] if stop.get("eta") else []
    if stop.get("inspection"):
        timing.append(f"现场检查约 {stop['inspection']} 分钟")
    if timing:
        st.caption(" · ".join(timing))
    st.subheader("到场看什么")
    st.write("\n".join(f"- {item}" for item in stop["checks"]))
    show_receipt_form(plan, crew, stop, token=token, remote_status=progress.get(road_id))
    show_field_archive(plan)


def show_field(plan, segments):
    st.title("现场回执")
    st.caption("先选路段，再登记结论和照片。正式回执自动进入「复盘证据」，参与后续预警排序。")
    with st.expander("在另一台设备打开班组任务", expanded=not plan):
        package = st.file_uploader("上传调度员发送的班组交接 JSON", type=["json"], key="crew_package")
        if st.button("打开班组任务", disabled=not package):
            try:
                st.session_state.field_plan = {**parse_crew_package(package.getvalue(), segments), "offline": True}
            except (ValueError, KeyError, TypeError, AttributeError):
                st.error("无法读取班组交接文件，请使用任务单旁下载的 JSON。")
    imported = st.session_state.get("field_plan")
    if imported:
        st.caption(f"已打开交接任务 · {imported['crews'][0]['name']} · 计划 {imported['id']}")
        if not plan or st.checkbox("登记已打开的交接任务", value=True):
            plan = imported
    if not plan:
        st.info("请先上传班组交接文件，或在调度台生成本轮计划。")
        return
    if plan["historical"] or plan.get("simulated"):
        st.info("这份计划用于演练，登记内容随本轮回执导出。")
    elif plan.get("offline"):
        st.info("已打开离线交接文件。请用调度员提供的手机接单码回传到共享工作区。")
    elif plan.get("emergency"):
        st.warning(f"应急响应 · {EMERGENCY_NOTE}")
    teams = {crew["id"]: crew for crew in plan["crews"] if crew["stops"]}
    if not teams:
        st.info("这份计划暂未分派路段。")
        return
    crew_id = st.selectbox("回执所属班组", list(teams), format_func=lambda key: crew_label(teams[key]))
    crew = teams[crew_id]
    stops = {stop["id"]: stop for stop in crew["stops"]}
    road_id = st.selectbox("巡检路段", list(stops), format_func=lambda key: f"{stops[key]['road']['map_name']} · {key}")
    with st.expander("本路段检查事项"):
        st.write("\n".join(f"- {check}" for check in stops[road_id]["checks"]))
    show_receipt_form(plan, crew, stops[road_id])
    show_field_archive(plan)


st.set_page_config(page_title=APP_TITLE, layout="wide")
map_widget = st.components.v2.component(
    "fengtai_field_map",
    html='<div class="fengtai-map-frame" aria-label="巡检地图"></div><p class="fengtai-map-status" role="status">正在加载地图…</p>',
    css=(ROOT / "static/leaflet/leaflet.css").read_text(encoding="utf-8") + "\n" +
        ".fengtai-map-frame{height:clamp(310px,45vw,480px);border:1px solid #b7cdca;border-radius:8px;overflow:hidden;background:#dae9e6}"
        ".fengtai-departure-map{width:100%;height:100%;background:#dae9e6;position:relative;z-index:0}"
        ".fengtai-map-pick,.fengtai-map-pick .leaflet-interactive{cursor:crosshair}"
        ".fengtai-map-status{margin:.4rem 0;font-size:.85rem;color:#475e51}",
    js=(ROOT / "static/leaflet/leaflet.js").read_text(encoding="utf-8") + "\n" +
       (ROOT / "map_picker.js").read_text(encoding="utf-8"), isolate_styles=False,
)


device_widget = st.components.v2.component(
    "fengtai_patrol_notifications",
    html='<div class="patrol-notice"><button class="patrol-notice-button" type="button">启用桌面通知</button>'
         '<span class="patrol-notice-status" role="status" aria-live="polite"></span></div>',
    js=(ROOT / "device_bridge.js").read_text(encoding="utf-8"), isolate_styles=False,
)

for state_key, default in [("locations", {}), ("field_records", {}), ("base_time", now_beijing()),
                           ("active_screen", HOME), ("nav_trail", [])]:
    if state_key not in st.session_state:
        st.session_state[state_key] = default
if "workspace" not in st.session_state:
    st.session_state.workspace = token_urlsafe(24)
if "dispatch_access" not in st.session_state:
    st.session_state.dispatch_access = {"current": st.session_state.get("plan"), "failed": False}
if "dispatch_inputs" not in st.session_state:
    st.session_state.dispatch_inputs = {}
if "crew_links" not in st.session_state:
    st.session_state.crew_links = {}
for key in list(st.session_state):
    if key.startswith("cfg_"):
        st.session_state.dispatch_inputs[key] = st.session_state[key]

catalog, ranking, tree_features, places = datasets()
st.html(ROOT / "style.css")
if shared_token := st.query_params.get("crew"):
    st.html('<span id="patrol-phone-view" hidden></span>')
    show_mobile(shared_token, catalog["segments"])
    st.stop()

if "fixed_profile_loaded" not in st.session_state:
    st.session_state.fixed_profile_loaded = True
    apply_profile(operator_profile(places))
restore_workspace(catalog["segments"], places)
if screen := st.session_state.pop("screen_next", None):
    set_screen(screen)
    if screen == RESULT:
        st.session_state.result_view = st.session_state.pop("result_view_next", None) or OVERVIEW
        st.session_state.result_crew = "team_1"
for key, next_key in (("evidence_view", "evidence_next"), ("evidence_basis", "basis_next")):
    if next_key in st.session_state:
        st.session_state[key] = st.session_state.pop(next_key)
for key, value in st.session_state.pop("next_settings", {}).items():
    st.session_state.pop(key, None)
    st.session_state.dispatch_inputs[key] = value
if st.session_state.get("result_view") == COMPARE:
    st.session_state.result_view = OVERVIEW
for key in ("result_view", "result_crew", "evidence_view", "evidence_basis"):
    if key in st.session_state:
        st.session_state[key] = st.session_state[key]

view = st.radio("工作区", SCREENS, horizontal=True, key="screen", label_visibility="collapsed",
                on_change=lambda: remember_screen(st.session_state.screen))
if st.session_state.nav_trail:
    st.button(f"← 返回{st.session_state.nav_trail[-1]}", on_click=go_back, key="previous_screen")
plan = st.session_state.get("plan")
if view == HOME:
    show_home()
    watch_panel(catalog, ranking, tree_features, places, expanded=True)
else:
    watch_panel(catalog, ranking, tree_features, places)
    if view == DESK:
        dispatch_board(catalog, ranking, tree_features, places)
    elif view == FIELD:
        show_field(plan, catalog["segments"])
    elif view == HISTORY:
        show_history_page(catalog, ranking, tree_features, places)
    elif view == EVIDENCE:
        show_evidence_page(plan, catalog)
    elif not plan:
        st.title("班组任务单")
        st.info("生成巡检计划后，这里会显示各班组的路线和检查清单。")
        st.button("去安排巡检", on_click=set_screen, args=(DESK,), type="primary")
    else:
        show_result(plan)
