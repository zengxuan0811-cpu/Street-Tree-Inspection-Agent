"""Interactive replay, route checking and historical comparison for the dispatch board."""

from datetime import timedelta
from math import ceil

import streamlit as st

from backtest import evaluate
from dispatch import distance
from paperwork import clock, route_for
from route_review import minutes_used
from timeline import crew_at, forecast_at


def show_timeline(plan, map_widget):
    st.subheader("风况与班组时间轴")
    weather = plan["weather"]
    cells = [cell for cell in weather.get("samples", []) if cell.get("road_count")]
    if not cells:
        st.caption("本轮只有公告或区级历史预报，时间轴仅回放预计巡检进度。")
    elif weather.get("simulated"):
        st.info("当前为模拟风况演示，按格点切换显示达标时段。")
    else:
        st.caption("地图使用逐小时预报，班组进度按计划到达与完成时刻回放。")
    total = max((minutes_used(crew) for crew in plan["crews"]), default=0)
    horizon = weather.get("hours", 0) * 60
    last = ceil(max(60, total, horizon) / 15) * 15
    minutes = st.slider("距排程起点（分钟）", 0, last, 0, step=15, key=f"timeline_{plan['id']}")
    moment = plan["at"] + timedelta(minutes=minutes)
    forecast = forecast_at(cells, moment, weather["trigger"]) if cells else []
    crew_status = [crew_at(crew, minutes) for crew in plan["crews"]]
    a, b, c = st.columns(3)
    a.metric("回放时刻（北京时间）", moment.strftime("%m-%d %H:%M"))
    b.metric("本小时预计达标格点", sum(point["tone"] == "active" for point in forecast) if forecast else "—")
    c.metric("预计已查路段", f"{sum(done for done, _ in crew_status)} / {plan['assigned']}")
    routes = []
    points = []
    for index, (crew, (done, status)) in enumerate(zip(plan["crews"], crew_status), 1):
        if not crew["stops"]:
            continue
        route = route_for(crew, plan["return_to_base"])
        routes.append({"points": route, "color": ("#336653", "#78639a", "#4e7a9d")[((index - 1) % 3)]})
        for i, (stop, point) in enumerate(zip(crew["stops"], route[1:]), 1):
            state = "预计已查" if i <= done else "预计巡检中" if stop["arrival"] <= minutes else "待检查"
            points.append({"lat": point["lat"], "lng": point["lng"], "label": f"班组 {index} · {point['label']} · {state}",
                           "badge": f"{index}-{i}", "tone": "done" if i <= done else "current" if state == "预计巡检中" else "next"})
    if routes or forecast:
        map_widget(key=f"timeline_map_{plan['id']}", data={"readonly": True, "forecast": forecast,
                   "timeline": points, "crewRoutes": routes})
    st.dataframe([{"班组": crew["name"], "回放状态": status, "预计完成 / 已排": f"{done} / {len(crew['stops'])}"}
                  for crew, (done, status) in zip(plan["crews"], crew_status)], hide_index=True, width="stretch")
    st.caption("班组状态是由任务单推演出的预计进度，实际完成情况以现场回执为准。")


def show_network(plan, crew, mode, legs, map_widget):
    route = route_for(crew, plan["return_to_base"])
    lines, connectors, rows = [], [], []
    for start, end, leg in zip(route, route[1:], legs):
        if leg:
            lines.append(leg["line"])
            connectors.extend(leg["connectors"])
        rows.append({"从": start["label"], "到": end["label"],
                     "直线（公里）": round(distance(start["lat"], start["lng"], end["lat"], end["lng"]), 2),
                     "沿路网（公里）": round(leg["road_km"], 2) if leg else None,
                     "点位接驳（米）": round(leg["snap_km"] * 1000) if leg else None,
                     "连接状态": "可沿路网连接" if leg else "未找到可核对的连接"})
    map_widget(key=f"network_{plan['id']}_{crew['id']}", data={"readonly": True, "selected": crew["start"],
               "route": route, "numbered": True, "networkLines": lines, "connectors": connectors,
               "segments": [stop["road"]["geometry"] for stop in crew["stops"]]})
    st.dataframe(rows, hide_index=True, width="stretch")
    st.caption(f"{mode}采用项目道路快照。沿路网距离与入口接驳分列。排班仍使用原工时估算，出发前应核对道路通行和现场入口。")
    if any(leg is None for leg in legs):
        st.warning("部分站点之间的路网连接不足，未为这些区间绘制沿路线路。")


def show_backtest(plan, dataset, catalog):
    st.subheader("风后复盘")
    if not plan["historical"]:
        st.info("可返回首页运行历史案例，再对照风后处置工单。")
        return
    events = dataset["events"]
    c1, c2, c3 = st.columns(3)
    c1.metric("应急备案", dataset["total"])
    c2.metric("有倒折候选路段", dataset["linked"])
    c3.metric("同时有事发时刻", sum(bool(event["at"]) for event in events))
    st.caption(f"排序冻结在 {plan['weather']['evidence_at']:%Y-%m-%d %H:%M}。只评价大风预警及其连续更新版本生效期间，"
               "事发晚于排程且能关联本轮路网的事后公开工单。")
    cases, excluded, rows = evaluate(plan, events, catalog)
    if not cases:
        st.info("本场景没有满足时间、路段范围和公开条件的复盘样本。")
    else:
        st.write("**同样班组、工时和候选范围，比较两种排序**")
        st.dataframe(rows, hide_index=True, width="stretch")
        st.caption("两种排序均从截止时点可获得的资料重新计算。复盘不使用无法确认采集时间的街景树点。")
        st.caption("工单数相同的路段按距最近班组出发地的距离排序。")
        for case in cases:
            filing = catalog["filings"][case["id"]]
            road = catalog["segments"][sorted(case["eligible_roads"])[0]]
            st.write(f"**{case['id']} · {case['when']:%m-%d %H:%M} 事发**")
            st.caption(f"{road['name'] or road['map_name']}附近 · 本轮有 {len(case['eligible_roads'])} 个候选路段 · {case['scope']}")
            published = filing["published_at"].replace("T", " ")[:16]
            st.markdown(f"首次公开于 {published}。[查看应急处置记录]({filing['reference']})")
        st.caption("命中指计划排入同一工单的任一候选路段。一宗工单仅计一次。该样本用于说明复盘方法。")
    if excluded:
        st.caption(f"事发时刻不详，未计入同场对比 · {'、'.join(excluded)}")
