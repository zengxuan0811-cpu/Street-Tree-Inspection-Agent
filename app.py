import csv
import gzip
import io
import json
import re
from datetime import datetime, timedelta, timezone
from functools import partial
from math import isfinite
from pathlib import Path

import streamlit as st


BEIJING_TIME = timezone(timedelta(hours=8))
APP_DIRECTORY = Path(__file__).resolve().parent
DEMO_WARNING = {
    "source": "demo",
    "title": "丰台大风预警（演示）",
    "level": "黄色",
    "area": "丰台区",
    "issued_at": datetime(2024, 5, 30, 9),
    "valid_from": datetime(2024, 5, 30, 13),
    "valid_until": datetime(2024, 5, 30, 20),
    "max_gust_mps": 20.0,
    "reference": "",
}
RANKING_FIELDS = ("路段ID", "道路名称", "起止范围", "优先分", "优先级", "排序依据")
DEFAULT_WARNING_ID = "BJ-676474"
FILING_ID = re.compile(r"FT\d{4}-\d{3}\b", re.IGNORECASE)
DEMO_RANKING = [
    dict(zip(RANKING_FIELDS, values))
    for values in [
        ("DEMO-01", "示例路段 A", "路口 A 至路口 B", 90, "高", "示例：曾有倒折备案，邻近学校"),
        ("DEMO-02", "示例路段 B", "路口 C 至公交站 D", 76, "较高", "示例：靠近公交站，历史有折枝记录"),
        ("DEMO-03", "示例路段 C", "路口 E 至路口 F", 61, "中", "示例：预警覆盖，沿线有人行道"),
    ]
]


@st.cache_data
def load_catalog(revision):
    with gzip.open(APP_DIRECTORY / "data" / "segment_catalog.json.gz", "rt", encoding="utf-8") as source:
        return json.load(source)


@st.cache_data
def load_team_ranking(revision):
    with gzip.open(APP_DIRECTORY / "data" / "ranking_full.csv.gz", "rb") as source:
        return read_ranking_csv(source.read())


def data_file_revision(name):
    return (APP_DIRECTORY / "data" / name).stat().st_mtime_ns


def historical_warning(warnings):
    warning_ids = sorted(warnings, key=lambda key: warnings[key]["issued_at"], reverse=True)
    default_index = warning_ids.index(DEFAULT_WARNING_ID) if DEFAULT_WARNING_ID in warnings else 0
    warning_id = st.selectbox(
        "预警记录", warning_ids, index=default_index,
        format_func=lambda key: (
            f"{warnings[key]['issued_at'][:16].replace('T', ' ')} · "
            f"{warnings[key]['kind']}{warnings[key]['level']} · {key}"
        ),
    )
    record = warnings[warning_id]
    issued_at = datetime.fromisoformat(record["issued_at"])
    valid_until = datetime.fromisoformat(record["valid_until"]) if record["valid_until"] else None
    st.write(record["description"] or "")
    st.caption(f"影响范围 {record['area'] or '待核'} · 丰台适用范围 {record['coverage'] or '待核'}")
    if record["reference"]:
        st.markdown(f"[打开原始预警公告]({record['reference']})")
    decision_at = st.datetime_input("历史调度时间", value=issued_at, key=f"historical_time_{warning_id}")
    warning = {
        "id": warning_id, "source": "historical_catalog", "title": f"{record['kind']}{record['level']}预警",
        "level": record["level"], "area": record["area"], "issued_at": issued_at, "valid_from": issued_at,
        "valid_until": valid_until, "max_gust_mps": record["max_gust_mps"], "reference": record["reference"],
        "forecast_run": record["forecast_run"], "forecast_status": record["forecast_status"],
        "forecast_at": beijing_iso(datetime.fromisoformat(record["forecast_at"])) if record["forecast_at"] else None,
        "impact_period": record["impact_period"],
    }
    return decision_at, warning


@st.cache_data
def load_map_data():
    with (APP_DIRECTORY / "data" / "place_index.csv").open(encoding="utf-8", newline="") as source:
        places = {
            row["id"]: {
                "name": row["name"], "category": row["category"],
                "lat": float(row["lat"]), "lng": float(row["lng"]), "source": "osm_poi",
            }
            for row in csv.DictReader(source)
        }
    return places


def beijing_iso(value):
    return value.replace(tzinfo=BEIJING_TIME).isoformat(timespec="minutes")


def warning_inputs(use_demo, default_time):
    if use_demo:
        warning = DEMO_WARNING.copy()
        st.info("演示预警。发布时间、时段和阵风均为示例值。")
        st.write(f"**{warning['title']}**　{warning['level']}预警")
        st.write(
            f"{warning['issued_at']:%Y-%m-%d %H:%M} 发布，"
            f"有效期 {warning['valid_from']:%Y-%m-%d %H:%M} 至 {warning['valid_until']:%Y-%m-%d %H:%M}，"
            f"预计最大阵风 {warning['max_gust_mps']:g} m/s。"
        )
        return warning

    title = st.text_input("预警名称", placeholder="如丰台区大风蓝色预警").strip()
    level_column, area_column = st.columns(2)
    level = level_column.selectbox("预警等级", ["蓝色", "黄色", "橙色", "红色", "原文未标明"])
    area = area_column.text_input("预警影响范围", value="丰台区").strip()
    issued_column, start_column, end_column = st.columns(3)
    issued_at = issued_column.datetime_input("预警发布时间", value=default_time)
    valid_from = start_column.datetime_input("预警生效时间", value=default_time)
    valid_until = end_column.datetime_input("预警结束时间", value=default_time + timedelta(hours=24))
    wind_column, reference_column = st.columns(2)
    max_gust = wind_column.number_input(
        "预计最大阵风（m/s，可选）", min_value=0.0, value=None, placeholder="原文无数值时留空"
    )
    reference = reference_column.text_input("预警来源（可选）", placeholder="官方通报名称或网页地址").strip()
    warning_id = st.text_input("预警 ID（可选）", placeholder="用于匹配同场景的排序文件").strip()
    return {
        "id": warning_id or None,
        "source": "manual",
        "title": title,
        "level": level,
        "area": area,
        "issued_at": issued_at,
        "valid_from": valid_from,
        "valid_until": valid_until,
        "max_gust_mps": max_gust,
        "reference": reference,
    }


def remember_place(team_id, places):
    place_id = st.session_state.get(f"place_{team_id}")
    if place_id:
        st.session_state.team_locations[team_id] = places[place_id]


def remember_map_click(team_id, map_key):
    picked = st.session_state[map_key].get("picked")
    if picked:
        st.session_state.team_locations[team_id] = {
            **picked,
            "name": f"地图选点 {picked['lng']:.6f}°E，{picked['lat']:.6f}°N",
            "source": "map_click",
        }
        st.session_state.pop(f"place_{team_id}", None)


def departure_picker(team_id):
    places = load_map_data()
    st.selectbox(
        "搜索出发地",
        options=list(places),
        index=None,
        format_func=lambda key: f"{places[key]['name']} · {places[key]['category']}",
        placeholder="输入几个字，例如丰台站、南站或医院",
        key=f"place_{team_id}",
        on_change=remember_place,
        args=(team_id, places),
    )
    map_key = f"departure_map_{team_id}"
    departure_map(
        key=map_key,
        data={"selected": st.session_state.team_locations.get(team_id), "showRoads": True},
        on_picked_change=partial(remember_map_click, team_id, map_key),
    )
    st.caption("地点搜索覆盖丰台及周边常见地标。地图与地点数据 © OpenStreetMap contributors。")


def team_inputs(team_count):
    teams = []
    for number in range(1, team_count + 1):
        team_id = f"team_{number:02d}"
        name_column, time_column, start_column = st.columns([1, 1, 2], vertical_alignment="center")
        name = name_column.text_input(f"班组 {number} 名称", value=f"巡检组 {number}").strip()
        available = time_column.number_input(
            f"班组 {number} 可用分钟", min_value=1, value=180, step=15
        )
        location = st.session_state.team_locations.get(team_id, {})
        start_column.write("出发地 · " + (location.get("name") or "待设置"))
        teams.append({
            "team_id": team_id,
            "name": name,
            "start_location": location.get("name"),
            "start_lat": location.get("lat"),
            "start_lng": location.get("lng"),
            "location_source": location.get("source"),
            "available_minutes": available,
        })
    return teams


def validate_inputs(target_area, decision_at, warning, teams):
    errors = []
    if not target_area:
        errors.append("请填写巡检范围。")
    if not warning["title"] or not warning["area"]:
        errors.append("请填写预警名称和影响范围。")
    valid_from, valid_until = warning["valid_from"], warning["valid_until"]
    missing_end = valid_until is None and warning["source"] != "historical_catalog"
    if missing_end or None in (decision_at, warning["issued_at"], valid_from):
        errors.append("请填写调度时间、预警发布时间和预警有效时段。")
    else:
        if valid_until is not None and valid_from >= valid_until:
            errors.append("预警结束时间必须晚于生效时间。")
        if decision_at < warning["issued_at"]:
            errors.append("调度时间不能早于这条预警的发布时间。")
        if valid_until is not None and decision_at >= valid_until:
            errors.append("调度时间必须早于预警结束时间。")
    for number, team in enumerate(teams, 1):
        if not team["name"] or not team["start_location"]:
            errors.append(f"请填写班组 {number} 的名称，并搜索或点选出发地。")
    return errors


def submit_plan(mode, target_area, decision_at, max_segments, warning, teams):
    if mode == "当前调度":
        decision_at = datetime.now(BEIJING_TIME).replace(tzinfo=None, second=0, microsecond=0)
    errors = validate_inputs(target_area, decision_at, warning, teams)
    st.session_state.plan_errors = errors
    if errors:
        return False
    st.session_state.plan_input = {
        "mode": "current" if mode == "当前调度" else "historical_replay",
        "target_area": target_area,
        "decision_at": beijing_iso(decision_at),
        "max_segments": max_segments,
        "weather": {
            **warning,
            **{field: beijing_iso(warning[field]) if warning[field] else None
               for field in ("issued_at", "valid_from", "valid_until")},
        },
        "teams": teams,
    }
    return True


def read_ranking_csv(contents):
    rows = csv.DictReader(io.StringIO(contents.decode("utf-8-sig")))
    missing = set(RANKING_FIELDS) - set(rows.fieldnames or [])
    if missing:
        raise ValueError("缺少列 " + "、".join(sorted(missing)))
    ranking = []
    segment_ids = set()
    for line, row in enumerate(rows, 2):
        entry = {key: (value or "").strip() for key, value in row.items() if key is not None}
        if not any(entry.values()):
            continue
        entry_key = (entry.get("预警ID"), entry["路段ID"])
        if not entry["路段ID"] or entry_key in segment_ids:
            raise ValueError(f"第 {line} 行的路段 ID 为空或重复。")
        try:
            score = float(entry["优先分"])
        except ValueError:
            score = float("nan")
        if not isfinite(score):
            raise ValueError(f"第 {line} 行的优先分须为有效数值。")
        entry["优先分"] = score
        ranking.append(entry)
        segment_ids.add(entry_key)
    if not ranking:
        raise ValueError("没有可展示的路段。")
    return sorted(ranking, key=lambda row: row["优先分"], reverse=True)


def show_plan_input(default_time, warnings):
    mode = st.radio("调度模式", ["当前调度", "历史推演"], index=1, horizontal=True)
    current = mode == "当前调度"
    if current:
        st.caption("录入当前预警。调度时间在提交时取北京时间。")
    else:
        st.caption("选择过去的调度时刻，按当时可获得的预警和记录进行推演。")
    history_source = None if current else st.radio(
        "历史预警来源", ["预警库", "手工录入历史预警", "载入演示预警"], horizontal=True
    )
    st.subheader("巡检范围与天气预警")
    scope_column, limit_column = st.columns([2, 1])
    target_area = scope_column.text_input("巡检范围", value="丰台区").strip()
    max_segments = limit_column.number_input("路段数上限（可选）", min_value=1, value=None, placeholder="不限")
    if history_source == "预警库":
        decision_at, warning = historical_warning(warnings)
    else:
        use_demo = history_source == "载入演示预警"
        decision_at = None if current else st.datetime_input(
            "历史调度时间", value=DEMO_WARNING["issued_at"],
            key="demo_decision_time" if use_demo else "historical_decision_time",
        )
        warning = warning_inputs(use_demo, default_time if current else (decision_at or DEMO_WARNING["issued_at"]))
    st.subheader("班组与工时")
    team_count = st.number_input("可用班组数", min_value=1, value=2, step=1)
    teams = team_inputs(team_count)
    team_options = {team["team_id"]: team["name"] or f"班组 {index}" for index, team in enumerate(teams, 1)}
    if st.session_state.get("active_team") not in team_options:
        st.session_state.active_team = next(iter(team_options))
    team_id = st.selectbox("为哪个班组设置出发地", list(team_options), format_func=team_options.__getitem__, key="active_team")
    departure_picker(team_id)
    if st.button("生成并查看结果", type="primary"):
        if submit_plan(mode, target_area, decision_at, max_segments, warning, teams):
            st.session_state.open_plan_result = True
            st.rerun()
    for error in st.session_state.get("plan_errors", []):
        st.error(error)


def preview_ranked_segments(ranking, segments, filings, warning):
    cutoff = datetime.fromisoformat(warning["issued_at"]).replace(tzinfo=None)
    official_history = warning["source"] == "historical_catalog"
    eligible = []
    outside = too_late = missing_segment = unavailable_filings = 0
    for row in ranking:
        segment = segments.get(row["路段ID"])
        if segment is None:
            missing_segment += 1
            continue
        if segment["jurisdiction"] == "区外参照":
            outside += 1
            continue
        latest = segment["latest_version"]
        if official_history and (not latest or datetime.fromisoformat(latest) >= cutoff):
            too_late += 1
            continue
        if official_history:
            evidence = " ".join(row.get(field, "") for field in ("历史备案号", "排序依据", "排序依据_简", "证据引用"))
            published = [filings.get(key.upper(), {}).get("published_at") for key in FILING_ID.findall(evidence)]
            if any(not date or datetime.fromisoformat(date) > cutoff for date in published):
                unavailable_filings += 1
                continue
        eligible.append(row)
    return eligible, outside, too_late, unavailable_filings, missing_segment


def ranked_results(ranking, segments, filings, plan_input):
    warning = plan_input["weather"]
    ranked, outside, too_late, unavailable_filings, missing = preview_ranked_segments(ranking, segments, filings, warning)
    st.caption(
        f"排序原表 {len(ranking):,} 条 · 区外参照 {outside:,} 条 · "
        f"历史版本未通过 {too_late:,} 条 · 备案公开时间未通过 {unavailable_filings:,} 条 · "
        f"无主表位置 {missing:,} 条 · 可查看 {len(ranked):,} 条"
    )
    if not ranked:
        st.info("这份排序表里没有满足本轮范围和数据版本条件的路段。")
        return

    ranked = ranked[:plan_input["max_segments"]]
    st.dataframe([
        {"原排名": row.get("排名", ""), "路段ID": row["路段ID"],
         "道路": segments[row["路段ID"]]["map_name"], "起止范围": segments[row["路段ID"]]["range"],
         "优先分": row["优先分"], "优先级": row["优先级"], "证据状态": row.get("证据状态", ""),
         "依据": row.get("排序依据_简") or row["排序依据"]}
        for row in ranked
    ], hide_index=True)
    with st.expander("查看路段证据与地图"):
        by_id = {row["路段ID"]: row for row in ranked}
        segment_id = st.selectbox("选择一个路段", list(by_id), format_func=lambda key: segments[key]["map_name"])
        segment = segments[segment_id]
        row = by_id[segment_id]
        st.write(row["排序依据"])
        if row.get("证据引用"):
            st.caption(row["证据引用"])
        if row.get("数据缺口"):
            st.caption("数据缺口 · " + row["数据缺口"])
        if row.get("建议动作"):
            st.write(row["建议动作"])
        departure_map(
            key="ranked_segment_map",
            data={"selected": {"lat": segment["lat"], "lng": segment["lng"]},
                  "segment": segment["geometry"], "showRoads": True, "readonly": True},
        )


def show_plan_output(segments, filings):
    plan_input = st.session_state.get("plan_input")
    if not plan_input:
        st.info("在「填写计划」中设置预警和班组，然后点击「生成并查看结果」。")
        return
    weather = plan_input["weather"]
    date_label = datetime.fromisoformat(plan_input["decision_at"]).strftime("%Y-%m-%d %H:%M")
    st.subheader(f"{plan_input['target_area']}巡检计划")
    mode_label = "历史推演" if plan_input["mode"] == "historical_replay" else "当前调度"
    st.caption(f"{mode_label} · 调度时间 {date_label} · {weather['title']}")
    if weather.get("forecast_run"):
        gust = weather.get("max_gust_mps")
        gust_text = "" if gust is None else f" · 24 整点最大阵风 {gust:.2f} m/s"
        st.caption(f"区域预报 {weather['forecast_run']}{gust_text} · {weather['forecast_status']}")
    st.table([
        {"班组": team["name"], "出发地": team["start_location"], "可用分钟": team["available_minutes"]}
        for team in plan_input["teams"]
    ])
    st.subheader("优先巡检路段")
    uploaded = st.file_uploader("查看本轮排序 CSV（可选）", type=["csv"], help="列名为 " + "、".join(RANKING_FIELDS))
    ranking = []
    warning_id = weather.get("id")
    if uploaded:
        try:
            candidates = read_ranking_csv(uploaded.getvalue())
        except UnicodeDecodeError:
            st.error("请上传 UTF-8 格式的 CSV。")
        except ValueError as error:
            st.error(str(error))
        else:
            if any(row.get("预警ID") for row in candidates):
                ranking = [row for row in candidates if row.get("预警ID") == warning_id]
                if not ranking:
                    st.warning("上传文件里的预警 ID 与本轮预警不一致。")
            else:
                st.caption("上传文件没有标记预警 ID。请核对文件适用的预警、范围和排序时间。")
                ranking = candidates if st.checkbox("确认上传文件对应本轮巡检计划") else []
    elif weather["source"] == "historical_catalog" and plan_input["target_area"] in ("丰台区", "北京市丰台区", "丰台全区"):
        ranking = [row for row in load_team_ranking(data_file_revision("ranking_full.csv.gz"))
                   if row.get("预警ID") == warning_id]
        if ranking:
            st.caption(f"组员提供的预警 {warning_id} 排序。页面筛选不合格路段，原评分和等级未重新计算。")
        else:
            st.info(f"预警 {warning_id} 已入库。该版本暂无配套排序，可上传对应的排序 CSV。")
    elif weather["source"] == "demo":
        st.info("以下为示例路段和评分，用于演示结果样式。")
        st.dataframe(DEMO_RANKING[:plan_input["max_segments"]], hide_index=True)
    else:
        st.info("本轮已生成计划输入。导入对应的排序 CSV 后可在这里查看路段清单。")
    if ranking:
        ranked_results(ranking, segments, filings, plan_input)
    st.caption("本页提供路段优先级和本轮资源，班组分配与推荐路线待接入。")
    st.download_button(
        "下载计划输入 JSON",
        data=json.dumps(plan_input, ensure_ascii=False, indent=2),
        file_name="巡检计划输入.json",
        mime="application/json",
    )
    with st.expander("查看计划输入 JSON"):
        st.json(plan_input)


st.set_page_config(page_title="丰台行道树巡检计划", layout="wide")
st.title("丰台行道树巡检计划")
st.caption("页面时间均为北京时间。")

departure_map = st.components.v2.component(
    "fengtai_departure_picker",
    html='<div class="fengtai-departure-map" aria-label="出发地点选地图"></div>'
    '<p class="fengtai-map-status" role="status">正在加载地图…</p>',
    css=(APP_DIRECTORY / "static" / "leaflet" / "leaflet.css").read_text(encoding="utf-8")
    + ".fengtai-departure-map { height: 380px; border-radius: 8px; background: #eaf0f3; }"
    ".fengtai-map-status { margin: 0.45rem 0 0; font-size: 0.9rem; }",
    js=(APP_DIRECTORY / "static" / "leaflet" / "leaflet.js").read_text(encoding="utf-8")
    + "\n" + (APP_DIRECTORY / "map_picker.js").read_text(encoding="utf-8"),
    isolate_styles=False,
)

if "initial_time" not in st.session_state:
    st.session_state.initial_time = datetime.now(BEIJING_TIME).replace(tzinfo=None, second=0, microsecond=0)
if "team_locations" not in st.session_state:
    st.session_state.team_locations = {}

catalog = load_catalog(data_file_revision("segment_catalog.json.gz"))
if st.session_state.pop("open_plan_result", False):
    st.session_state.planner_view = "计划结果"
input_tab, result_tab = st.tabs(["填写计划", "计划结果"], key="planner_view", on_change="rerun")
with input_tab:
    show_plan_input(st.session_state.initial_time, catalog["warnings"])
with result_tab:
    show_plan_output(catalog["segments"], catalog["filings"])
