import base64
import csv
import gzip
import io
import json
from datetime import datetime, timedelta, timezone
from functools import partial
from math import isfinite
from pathlib import Path
from uuid import uuid4
from zipfile import BadZipFile

import requests
import streamlit as st

from dispatch import FILING_ID, RECENT_STATES, allocate, historical_evidence, rank_roads, scoped_roads
from forecast import forecast_points, forecast_summary, get_hourly
from paperwork import archive_observations, clock, crew_package, crew_sheet, field_archive, parse_crew_package, photo_type, route_for


ROOT = Path(__file__).resolve().parent
BEIJING = timezone(timedelta(hours=8))
HISTORY_DEFAULT = "BJ-676474"
LIVE, HISTORY = "风前部署", "历史推演"
DESK, RESULT, FIELD = "调度台", "班组任务单", "现场回执"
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


@st.cache_data(ttl=900, max_entries=24, show_spinner=False)
def hourly_forecast(points, hours):
    return get_hourly(points, hours), now_beijing()


@st.cache_data(show_spinner=False)
def hero_image():
    return base64.b64encode((ROOT / "static/street-before-wind.webp").read_bytes()).decode("ascii")


def hero():
    st.html(ROOT / "style.css")
    st.html(f'''<header class="wind-hero"><div class="wind-intro"><p class="wind-place">北京 · 丰台</p>
        <h1>风来之前</h1><p class="wind-subtitle">行道树巡检调度台</p>
        <p class="wind-description">沿着熟悉的街巷，在风起前先看一遍树。</p></div>
        <img alt="大风前，北京街旁两位巡检员查看行道树的场景插画" src="data:image/webp;base64,{hero_image()}"></header>''')


def set_screen(screen):
    st.session_state.screen = screen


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


def pick_location(key, places, label, radius=None):
    st.selectbox(label, list(places), index=None, key=f"place_{key}",
                 format_func=lambda value: f"{places[value]['name']} · {places[value]['category']}",
                 placeholder="输入地点名称，例如丰台站、南苑医院", on_change=remember_place, args=(key, places))
    selected = st.session_state.locations.get(key)
    map_widget(key=f"map_{key}", data={"selected": selected, "radius": radius,
               "hint": "在地图上点击中心点。" if radius else "在地图上点击班组出发地点。"},
               on_picked_change=partial(remember_point, key))
    if selected:
        st.caption(f"已保存 · {selected['name']} · {selected['source']}")
    with st.expander("输入经纬度"):
        lat, lng = st.columns(2)
        lat.number_input("纬度 °N", 39.5, 40.1, float((selected or {}).get("lat", 39.855)),
                         format="%.6f", key=f"lat_{key}")
        lng.number_input("经度 °E", 115.8, 116.8, float((selected or {}).get("lng", 116.277)),
                         format="%.6f", key=f"lng_{key}")
        st.button("确认坐标", key=f"coord_{key}", on_click=remember_coordinates, args=(key,))
    return selected


def historical_inputs(warnings):
    ids = sorted((key for key, item in warnings.items() if "大风" in item["kind"]),
                 key=lambda key: warnings[key]["issued_at"], reverse=True)
    key = st.selectbox("历史预警", ids, index=ids.index(HISTORY_DEFAULT) if HISTORY_DEFAULT in ids else 0, key="cfg_history", format_func=lambda i:
                       f"{warnings[i]['issued_at'][:16].replace('T', ' ')} · {warnings[i]['kind']}{warnings[i]['level']} · {i}")
    record = warnings[key]
    issued = datetime.fromisoformat(record["issued_at"])
    end = datetime.fromisoformat(record["valid_until"]) if record["valid_until"] else None
    at = st.datetime_input("历史调度时刻（北京时间）", issued, key=f"cfg_history_at_{key}")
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
    # The workbook identifies the selected pre-warning snapshot by notice issue timestamp.
    gust = record.get("max_gust_mps")
    forecast_at = record.get("forecast_at")
    if not forecast_at or datetime.fromisoformat(forecast_at) > issued:
        gust = None
    return at, {"id": key, "title": record["kind"] + record["level"] + "预警", "level": record["level"],
                "max_gust_mps": gust, "source": "2023–2024 历史预警库", "evidence_at": issued}, upload, errors


def live_inputs():
    source = st.radio("天气来源", ["在线阵风预报", "录入正式预警"], horizontal=True, key="cfg_weather")
    if source == "在线阵风预报":
        left, right = st.columns(2)
        hours = left.selectbox("预报时段", [24, 48], format_func=lambda value: f"未来 {value} 小时", key="cfg_hours")
        threshold = right.number_input("用于调度的阵风触发值（m/s）", 5.0, 40.0, 13.9, 0.5, key="cfg_trigger")
        st.caption("按 Open-Meteo 小时预报筛查预计达到触发值的区域。触发值可按项目方案调整，正式预警请按公告录入。")
        return {"title": "在线阵风预报", "source": "Open-Meteo", "hours": hours,
                "trigger": threshold, "level": ""}, []

    base = st.session_state.base_time
    left, right = st.columns([2, 1])
    title = left.text_input("公告名称", placeholder="例如 丰台区大风蓝色预警", key="cfg_notice").strip()
    level = right.selectbox("预警等级", ["蓝色", "黄色", "橙色", "红色", "原文未标明"], key="cfg_level")
    st.caption("按公告选择影响范围。局部预警可在下方点选影响中心并设置半径。")
    left, middle, right = st.columns(3)
    issued = left.datetime_input("公告发布时间", base, key="cfg_issued")
    start = middle.datetime_input("预计大风开始", base + timedelta(hours=4), key="cfg_start")
    end = right.datetime_input("预计大风结束", base + timedelta(hours=24), key="cfg_end")
    left, right = st.columns(2)
    gust = left.number_input("公告预计最大阵风（m/s，可留空）", 0.0, 80.0, value=None, step=0.5, key="cfg_gust")
    reference = right.text_input("公告来源", placeholder="发布机构、公告编号或网址", key="cfg_reference").strip()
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
    count = columns[0].number_input("可用班组数", 1, 10, 2, key="cfg_count")
    maximum = columns[1].number_input("本批路段数上限", 1, 200, 30, key="cfg_maximum")
    back = columns[2].checkbox("工时预留返回出发点", value=True, key="cfg_back")
    teams = []
    for index in range(1, count + 1):
        key = f"team_{index}"
        name, minutes, speed = st.columns([2, 1, 1])
        team = {"id": key, "name": name.text_input(f"班组 {index} 名称", f"巡检组 {index}", key=f"cfg_name_{index}").strip(),
                "minutes": minutes.number_input(f"班组 {index} 可用分钟", 1, 720, 180, 15, key=f"cfg_minutes_{index}"),
                "speed": speed.number_input(f"班组 {index} 计划速度（km/h）", 3, 65, 25, 1, key=f"cfg_speed_{index}")}
        teams.append(team)
    options = {team["id"]: team["name"] or team["id"] for team in teams}
    selected = st.selectbox("为哪个班组选出发地", list(options), format_func=options.__getitem__)
    pick_location(selected, places, "搜索班组出发地")
    for team in teams:
        team["start"] = st.session_state.locations.get(team["id"])
    st.caption("　｜　".join(f"{team['name'] or team['id']} · {team['start']['name'] if team['start'] else '待设置'}" for team in teams))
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


def run_plan(catalog, ranking, trees, historical, at, weather, center, radius, area, teams, maximum, back, upload):
    cutoff = weather["evidence_at"] if historical else at
    universe = scoped_roads(catalog["segments"], cutoff=cutoff, historical=historical)
    roads = scoped_roads(universe, center, radius) if center else universe
    if not roads:
        raise ValueError("所选影响范围内没有可用的丰台区路段，请调整范围。")
    score_source = "历史备案与路段证据重新筛查" if historical else "历史备案、树木线索与本轮天气重新筛查"
    window = None
    if not historical and "trigger" in weather:
        points = forecast_points(roads)
        raw, fetched = hourly_forecast(points, weather["hours"])
        samples, first = forecast_summary(raw, points, at, weather["trigger"])
        if not samples:
            raise ValueError("在线预报未返回可用的阵风数据。可尝试录入正式预警。")
        weather.update(samples=samples, first_wind=first, fetched=fetched,
                       max_gust_mps=max(sample["gust"] for sample in samples))
    if not historical and weather.get("first_wind"):
        window = max(0, int((weather["first_wind"] - at).total_seconds() // 60))

    filings = catalog["filings"]
    observed, density, unique = historical_evidence(universe, filings, cutoff)
    source = None
    if historical and upload:
        source = snapshot_ranking(csv_ranking(upload, weather["id"]), roads, filings, cutoff)
        score_source = "已上传的同预警排序 · 按时点筛选"
    elif historical and weather["id"] == HISTORY_DEFAULT:
        source = snapshot_ranking(ranking, roads, filings, cutoff)
        score_source = "组员提供的历史排序 · 按时点筛选"
    if historical and cutoff < datetime(2024, 5, 30, 14, 10):
        # The tree summaries come from the supplied May 2024 ranking snapshot.
        trees = {}
    findings = {} if historical else st.session_state.observations
    ranked = rank_roads(roads, observed, density, filings, trees, findings, weather, source)
    crews, unassigned = allocate(ranked, teams, maximum, window, back)
    return {"id": uuid4().hex[:10], "at": at, "area": area, "weather": weather, "count": len(roads),
            "evidence_count": unique, "ranked": ranked, "crews": crews, "unassigned": unassigned,
            "assigned": sum(len(crew["stops"]) for crew in crews), "window": window, "score_source": score_source,
            "return_to_base": back, "historical": historical}


def import_feedback(catalog):
    with st.expander("带入此前的现场回执"):
        archive = st.file_uploader("上传先前下载的风前部署回执 ZIP", type=["zip"], key="field_import")
        if st.button("用于后续排序", disabled=not archive):
            try:
                observations = archive_observations(archive.getvalue(), catalog["segments"], now_beijing())
                for road, value in observations.items():
                    previous = st.session_state.observations.get(road)
                    if not previous or value["time"] >= previous["time"]:
                        st.session_state.observations[road] = value
            except (BadZipFile, ValueError, KeyError, TypeError, AttributeError, OSError):
                st.error("无法读取这份回执 ZIP，请选择从本应用导出的部署回执。")
            else:
                st.success(f"已读取 {len(observations)} 个路段的反馈。")


def dispatch_board(catalog, ranking, trees, places):
    mode = st.radio("工作模式", [LIVE, HISTORY], horizontal=True, key="cfg_mode")
    historical = mode == HISTORY
    st.subheader("预警与影响范围")
    if historical:
        at, weather, upload, errors = historical_inputs(catalog["warnings"])
    else:
        at, upload = None, None
        weather, errors = live_inputs()
    area_type = st.radio("地理筛选", ["丰台全区", "在地图上圈定局部范围"], horizontal=True, key="cfg_area")
    center, radius, area = None, 0, "丰台全区"
    if area_type != "丰台全区":
        radius = st.slider("影响半径（km）", 0.5, 20.0, 3.0, 0.5, key="cfg_radius")
        center = pick_location("impact", places, "搜索影响范围中心", radius)
        if center:
            area = f"{center['name']}周边 {radius:g} km · 丰台区内"
        else:
            errors.append("请搜索或在地图点选预警影响中心。")
    st.subheader("班组与工时")
    teams, maximum, back = team_inputs(places)
    if not historical:
        import_feedback(catalog)
    label = "生成历史推演" if historical else "生成风前部署与班组任务单"
    if st.button(label, type="primary"):
        errors.extend(f"请为班组 {index} 填写名称并设置出发地。"
                      for index, team in enumerate(teams, 1) if not team["name"] or not team["start"])
        if errors:
            for error in errors:
                st.error(error)
            return
        try:
            with st.spinner("正在筛查受影响路段，并用各班组的可用工时安排访问顺序…"):
                plan = run_plan(catalog, ranking, trees, historical, at or now_beijing(), weather, center,
                                radius, area, teams, maximum, back, upload)
        except requests.RequestException:
            st.error("暂时无法取得在线阵风预报。可稍后重试，或按正式公告录入预警。")
        except (UnicodeError, ValueError) as error:
            st.error(str(error))
        else:
            st.session_state.plan = plan
            st.session_state.screen_next = RESULT
            st.rerun()


def show_result(plan, filings):
    mode = HISTORY if plan["historical"] else LIVE
    st.subheader(f"{mode} · {plan['area']}")
    weather = plan["weather"]
    st.write(f"**{weather['title']}**　｜　{weather['source']}")
    gust = weather.get("max_gust_mps")
    details = [f"调度 {clock(plan)}", plan["score_source"]]
    if gust is not None:
        details.append(f"范围内预报峰值 {gust:.1f} m/s")
    if weather.get("fetched"):
        details.append(f"获取 {weather['fetched']:%m-%d %H:%M} · {len(weather['samples'])} 个采样点")
    if weather.get("first_wind"):
        details.append(f"预计风前窗口至 {weather['first_wind']:%m-%d %H:%M}")
    st.caption("　｜　".join(details))
    a, b, c, d = st.columns(4)
    a.metric("范围内路段", f"{plan['count']:,}")
    b.metric("进入优先序列", f"{len(plan['ranked']):,}")
    c.metric("本批已排", plan["assigned"])
    d.metric("候补路段", f"{len(plan['unassigned']):,}")
    if not plan["ranked"]:
        st.info("本范围内尚未发现达到触发值的路段。" if "trigger" in weather else "这个范围没有符合本次历史条件的排序记录。")
    elif plan["window"] == 0:
        st.warning("预计大风已到达，风前可用工时为 0。本次只保留待复查路段清单。")
    elif not plan["assigned"]:
        st.warning("当前工时与出发地条件下没有排入的任务，可调整班组资源或范围。")
    st.subheader("各班组任务单")
    st.caption("任务单可独立下载。地图虚线表示访问顺序，单程按直线距离 × 1.45 和班组速度估算。工时包含路上、现场检查和所选的返程。")
    if plan["window"] is not None:
        st.caption(f"本轮风前窗口约 {plan['window']} 分钟，各班组按其可用工时与这一窗口中较短的时间排程。")
    for crew in plan["crews"]:
        with st.container(border=True):
            st.markdown(f"### {crew['name']} · 巡检任务单")
            used = crew["used"] + crew["return_minutes"]
            st.write(f"{len(crew['stops'])} 处 · 占用 {used} / {crew['budget']} 分钟 · 出发 {crew['start']['name']}")
            st.download_button(f"下载 {crew['name']} 任务单（可打印）", data=crew_sheet(plan, crew),
                               file_name=f"{crew['id']}-{plan['id']}-巡检任务单.html", mime="text/html",
                               key=f"sheet_{crew['id']}", type="primary", on_click="ignore")
            if crew["stops"]:
                st.download_button("下载班组交接文件（供另一设备登记）", data=crew_package(plan, crew),
                                   file_name=f"{crew['id']}-{plan['id']}-班组交接.json", mime="application/json",
                                   key=f"package_{crew['id']}", on_click="ignore")
            if not crew["stops"]:
                st.caption("本班组暂未分到路段。任务单保留班组信息和可用工时。")
                continue
            with st.expander("查看路线、到达时间和逐站检查事项"):
                route = route_for(crew, plan["return_to_base"])
                st.write(" → ".join(point["label"] for point in route))
                map_widget(key=f"route_{plan['id']}_{crew['id']}",
                           data={"readonly": True, "selected": crew["start"], "route": route,
                                 "segments": [stop["road"]["geometry"] for stop in crew["stops"]]})
                for index, stop in enumerate(crew["stops"], 1):
                    road = stop["road"]
                    st.markdown(f"**{index}. {road['map_name']} · {stop['level']}**")
                    st.caption(f"{road['range'] or ''} · {road['lng']:.5f}°E，{road['lat']:.5f}°N · "
                               f"预计抵达 {clock(plan, stop['arrival'])} · 检查 {stop['inspection']} 分钟")
                    st.write("\n".join(f"- {check}" for check in stop["checks"]))
                    if stop["evidence"]:
                        st.caption(" · ".join(stop["evidence"]))
                    for ref in stop["filings"]:
                        item = filings[ref]
                        if str(item.get("reference") or "").startswith("https://"):
                            st.markdown(f"[备案 {ref} · {item.get('location') or '原公告'}]({item['reference']})")
    with st.expander("优先排序与候补清单"):
        assigned = {item["id"]: crew["name"] for crew in plan["crews"] for item in crew["stops"]}
        reasons = {item["id"]: item["reason"] for item in plan["unassigned"]}
        if plan["ranked"]:
            st.dataframe([{"路段": row["road"]["map_name"], "ID": row["id"], "优先分": row["score"],
                           "等级": row["level"], "依据": " · ".join(row["evidence"]),
                           "安排": assigned.get(row["id"]) or reasons.get(row["id"], "候补")}
                          for row in plan["ranked"]], hide_index=True)
    st.caption(f"当前可用路网共关联 {plan['evidence_count']} 宗已公开倒折工单。重复候选路段在历史密度估计中分摊同一工单。街景树点需现场核对，评分用于安排先后。")
    st.button("去登记现场回执", type="secondary", on_click=set_screen, args=(FIELD,), disabled=not plan["assigned"])


def save_field(plan, road_id, road, crew, status, location, note, photos, keep_photos):
    records = st.session_state.field_records.setdefault(plan["id"], {})
    previous = records.get(road_id, {})
    if len(photos) > 3:
        raise ValueError("每条回执最多保留 3 张照片。")
    assets = [] if photos or not keep_photos else previous.get("photos", [])
    for photo in photos:
        content = photo.getvalue()
        assets.append((photo_type(photo.name, content), content))
    existing = sum(len(data) for plan_records in st.session_state.field_records.values()
                   for old in plan_records.values() if old is not previous for _, data in old["photos"])
    if existing + sum(len(data) for _, data in assets) > 80 * 1024 * 1024:
        raise ValueError("本次会话照片总量已达上限，请先下载归档，再开启新会话。")
    timestamp = now_beijing().isoformat()
    records[road_id] = {"road_id": road_id, "road": road, "crew": crew, "status": status,
                        "location": location.strip(), "note": note.strip(), "time": timestamp, "photos": assets}
    if not plan["historical"]:
        st.session_state.observations[road_id] = {"time": timestamp, "status": status,
            "note": "；".join(filter(None, [location.strip(), note.strip()]))[:180]}


def show_field(plan, segments):
    st.subheader("现场回执")
    st.caption("在当前会话填写状态和照片。下载 ZIP 后可留档，其中包含回执表和原始照片。")
    with st.expander("在另一台设备打开班组任务", expanded=not plan):
        package = st.file_uploader("上传调度员发送的班组交接 JSON", type=["json"], key="crew_package")
        if st.button("打开班组任务", disabled=not package):
            try:
                st.session_state.field_plan = parse_crew_package(package.getvalue(), segments)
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
    if plan["historical"]:
        st.info("这份计划来自历史推演。登记内容随本轮回执导出。")
    teams = {crew["id"]: crew for crew in plan["crews"] if crew["stops"]}
    if not teams:
        st.info("这份计划暂未分派路段。")
        return
    crew_id = st.selectbox("回执所属班组", list(teams), format_func=lambda key: teams[key]["name"])
    crew = teams[crew_id]
    stops = {stop["id"]: stop for stop in crew["stops"]}
    road_id = st.selectbox("巡检路段", list(stops), format_func=lambda key: f"{stops[key]['road']['map_name']} · {key}")
    road = stops[road_id]["road"]["map_name"]
    with st.expander("本路段检查事项"):
        st.write("\n".join(f"- {check}" for check in stops[road_id]["checks"]))
    records = st.session_state.field_records.get(plan["id"], {})
    saved = records.get(road_id, {})
    if saved:
        st.success(f"最近登记 · {saved['status']} · {saved['time'].replace('T', ' ')} · {len(saved['photos'])} 张照片")
        for _, img in saved["photos"]:
            st.image(img, width=230)
    with st.form(f"feedback_{plan['id']}_{road_id}", clear_on_submit=False):
        status = st.radio("检查结论", RECENT_STATES, index=RECENT_STATES.index(saved.get("status", "正常")), horizontal=True)
        location = st.text_input("现场位置 / 树号（如有）", value=saved.get("location", ""), max_chars=150)
        note = st.text_area("现场说明", value=saved.get("note", ""), max_chars=1000,
                            placeholder="可登记异常部位、靠近的门牌和后续复查事项")
        photos = st.file_uploader("现场照片（最多 3 张，每张 4 MB）", type=["jpg", "jpeg", "png", "webp"],
                                  accept_multiple_files=True)
        keep = st.checkbox("未上传新照片时保留已登记照片", value=True) if saved.get("photos") else False
        submitted = st.form_submit_button("保存现场回执", type="primary")
    if submitted:
        try:
            save_field(plan, road_id, road, crew["name"], status, location, note, photos or [], keep)
        except ValueError as error:
            st.error(str(error))
        else:
            st.rerun()
    if records:
        st.download_button("下载现场回执 ZIP（含照片）", data=field_archive(plan, records.values()),
                           file_name=f"{plan['id']}-现场回执.zip", mime="application/zip", on_click="ignore")
        st.dataframe([{"道路": item["road"], "班组": item["crew"], "状态": item["status"],
                       "照片": len(item["photos"]), "登记时间": item["time"].replace("T", " ")}
                      for item in records.values()], hide_index=True)


st.set_page_config(page_title="风来之前 · 丰台行道树巡检", layout="wide")
map_widget = st.components.v2.component(
    "fengtai_field_map",
    html='<div class="fengtai-departure-map" aria-label="巡检地图"></div><p class="fengtai-map-status" role="status">正在加载地图…</p>',
    css=(ROOT / "static/leaflet/leaflet.css").read_text(encoding="utf-8") + "\n" +
        ".fengtai-departure-map{height:330px;border-radius:10px;background:#e5ece6;position:relative;z-index:0}"
        ".fengtai-map-pick,.fengtai-map-pick .leaflet-interactive{cursor:crosshair}"
        ".fengtai-map-status{margin:.4rem 0;font-size:.85rem;color:#475e51}",
    js=(ROOT / "static/leaflet/leaflet.js").read_text(encoding="utf-8") + "\n" +
       (ROOT / "map_picker.js").read_text(encoding="utf-8"), isolate_styles=False,
)

for state_key, default in [("locations", {}), ("observations", {}), ("field_records", {}), ("base_time", now_beijing())]:
    if state_key not in st.session_state:
        st.session_state[state_key] = default
if screen := st.session_state.pop("screen_next", None):
    st.session_state.screen = screen
for setting in list(st.session_state):
    if setting.startswith("cfg_"):
        st.session_state[setting] = st.session_state[setting]

catalog, ranking, tree_features, places = datasets()
hero()
view = st.radio("工作区", [DESK, RESULT, FIELD], horizontal=True, key="screen", label_visibility="collapsed")
plan = st.session_state.get("plan")
if view == DESK:
    dispatch_board(catalog, ranking, tree_features, places)
elif view == FIELD:
    show_field(plan, catalog["segments"])
elif not plan:
    st.info("请在调度台选择预警、范围和班组，再生成本轮计划。")
    st.button("返回调度台", on_click=set_screen, args=(DESK,))
else:
    show_result(plan, catalog["filings"])
