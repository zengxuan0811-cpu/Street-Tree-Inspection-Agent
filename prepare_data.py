"""Build the app's data snapshot from the two files supplied by the project team."""

import argparse
import csv
import gzip
import json
import shutil
from datetime import date, datetime, time
from pathlib import Path

from openpyxl import load_workbook


SEGMENT_COLUMNS = {
    "道路名称": "name", "地图显示名": "map_name", "起止范围": "range",
    "辖区关系": "jurisdiction", "区内长度(m)": "length_m", "道路等级": "road_class",
    "定位经度": "lng", "定位纬度": "lat", "GeoJSON几何": "geometry",
    "道路版本时间": "road_version", "道路及设施最晚版本时间": "latest_version",
    "通行限制": "access", "单行标记": "oneway",
    "街景树点数": "tree_points", "全部参照备案号": "filing_refs",
    "2023倒折线索号": "broken_2023", "2024倒折线索号": "broken_2024",
    "最近学校": "school", "距学校(m)": "school_m",
    "最近医院": "hospital", "距医院(m)": "hospital_m",
    "最近公交站": "bus", "距公交站(m)": "bus_m",
    "是否邻近人行道": "sidewalk", "距独立人行道(m)": "sidewalk_m",
}
WARNING_COLUMNS = {
    "预警ID": "id", "类型": "kind", "级别": "level", "发布时间": "issued_at",
    "版本结束时间": "valid_until", "影响区域": "area", "丰台适用范围": "coverage",
    "预计影响时段": "impact_period", "市级预警内容": "description", "公告来源": "reference",
    "预报批次": "forecast_run", "预报起报时间": "forecast_at",
    "24整点最大阵风(m/s)": "max_gust_mps", "数值预报核验": "forecast_status",
    "最迟文件归档时间": "forecast_archived_at",
}


def project_sheet(sheet, key, fields):
    rows = iter(sheet.values)
    columns = next(rows)
    indexes = {target: columns.index(source) for source, target in fields.items()}
    key_index = columns.index(key)
    records = {}
    for row in rows:
        if not row or row[key_index] is None:
            continue
        record_id = str(row[key_index]).strip()
        if record_id in records:
            raise ValueError(f"{sheet.title} 有重复主键 {record_id}")
        record = {field: row[index] for field, index in indexes.items()}
        if "geometry" in record:
            record["geometry"] = json.loads(record["geometry"])
        records[record_id] = record
    return records


def encode_date(value):
    if isinstance(value, (datetime, time)):
        return value.isoformat()
    raise TypeError(type(value).__name__)


def review_snapshot(sheet):
    records = project_sheet(sheet, "备案号", {
        "事发日期": "incident_on", "事发时刻": "incident_time",
        "倒折候选路段ID": "candidate_ids", "空间说明": "scope_note",
    })
    linked = {key: row for key, row in records.items() if row["candidate_ids"]}
    events = []
    for case_id, row in linked.items():
        if not row["incident_on"]:
            continue
        day = row["incident_on"]
        if isinstance(day, datetime):
            day = day.date()
        elif isinstance(day, str):
            day = date.fromisoformat(day)
        event_time = row["incident_time"]
        if isinstance(event_time, str):
            event_time = time.fromisoformat(event_time)
        events.append({"id": case_id, "date": day.isoformat(), "at": datetime.combine(day, event_time) if event_time else None,
                       "roads": str(row["candidate_ids"]).split(","), "scope": row["scope_note"]})
    return {"total": len(records), "linked": len(linked), "events": events}


def prepare(master_path, ranking_path):
    data_dir = Path(__file__).resolve().parent / "data"
    data_dir.mkdir(exist_ok=True)
    workbook = load_workbook(master_path, read_only=True, data_only=True, keep_links=False)
    try:
        segments = project_sheet(workbook["路段主表"], "路段ID", SEGMENT_COLUMNS)
        warnings = project_sheet(workbook["预警库"], "预警ID", WARNING_COLUMNS)
        filings = project_sheet(workbook["备案索引"], "备案号", {
            "首次公开时间": "published_at", "事件类别": "kind", "具体问题": "issue",
            "处置地点": "location", "原表链接": "reference", "天气描述": "weather",
        })
        review = review_snapshot(workbook["备案索引"])
    finally:
        workbook.close()
    with ranking_path.open(encoding="utf-8-sig", newline="") as source:
        ranking_keys = set()
        for row in csv.DictReader(source):
            key = (row["预警ID"], row["路段ID"])
            if key in ranking_keys or key[0] not in warnings or key[1] not in segments:
                raise ValueError(f"排序表存在重复或无法关联的键 {key}")
            ranking_keys.add(key)
    if not ranking_keys:
        raise ValueError("排序表没有数据。")

    (data_dir / "review_events.json").write_text(
        json.dumps(review, ensure_ascii=False, default=encode_date, indent=2) + "\n", encoding="utf-8")
    with gzip.open(data_dir / "segment_catalog.json.gz", "wt", encoding="utf-8") as target:
        json.dump({"segments": segments, "warnings": warnings, "filings": filings}, target, ensure_ascii=False,
                  default=encode_date, separators=(",", ":"))
    with ranking_path.open("rb") as source, gzip.open(data_dir / "ranking_full.csv.gz", "wb") as target:
        shutil.copyfileobj(source, target)
    print(f"{len(segments)} 路段，{len(warnings)} 预警，{len(ranking_keys)} 排序记录")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="更新丰台巡检应用的路段与排序数据")
    parser.add_argument("master", type=Path)
    parser.add_argument("ranking", type=Path)
    arguments = parser.parse_args()
    prepare(arguments.master, arguments.ranking)
