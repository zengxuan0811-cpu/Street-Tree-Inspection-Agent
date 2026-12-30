"""Private per-browser patrol ledger, including normalized inspection imports."""

import csv
import io
import json
import os
import re
import sqlite3
from collections import defaultdict
from math import isfinite
from contextlib import contextmanager
from datetime import date, datetime, time, timezone, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import gettempdir

from openpyxl import load_workbook

from dispatch import FILING_ID, RECENT_STATES, distance


WORKSPACE = re.compile(r"[A-Za-z0-9_-]{32}")
STATUS = {**{x: x for x in RECENT_STATES}, "有隐患": "发现隐患", "异常": "发现隐患", "倒伏": "发现隐患",
          "断枝": "发现隐患", "折断": "发现隐患", "已修复": "正常", "已处理": "正常", "维修完成": "正常",
          "已处置": "正常", "待复查": "需要复查", "待处理": "需要复查"}
HEADERS = {"road": ("路段ID", "路段编号", "road_id", "segment_id"),
           "road_name": ("道路名称", "路段名称", "道路", "road_name", "路名", "最近具名路", "OSM道路"),
           "tree": ("树号", "树木编号", "树木ID", "单株编号", "tree_id", "确认树号"),
           "time": ("记录时间", "巡检时间", "维修时间", "检查日期", "处置日期", "checked_at", "事发日期", "日期", "备案日期"),
           "status": ("检查结论", "状态", "处理状态", "结果", "status", "事件类别", "具体问题"),
           "note": ("检查事项", "备注", "现场说明", "处置详情", "note", "具体问题"),
           "lat": ("纬度", "纬度°N", "lat", "latitude", "定位纬度"),
           "lng": ("经度", "经度°E", "lng", "lon", "longitude", "定位经度"),
           "filing": ("备案号",), "action": ("处置方式",), "published": ("备案日期",),
           "location": ("处置地点", "现场位置", "位置")}


def recorded_time(value):
    if isinstance(value, datetime):
        result = value
    elif isinstance(value, date):
        result = datetime.combine(value, time.min)
    else:
        text = str(value or "").strip().replace("年", "-").replace("月", "-").replace("日", "").replace("/", "-")
        result = datetime.fromisoformat(text)
    if result.tzinfo:
        result = result.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None)
    return result.isoformat(timespec="seconds")


class Ledger:
    def __init__(self, destination=None):
        self.destination = Path(destination or os.environ.get("PATROL_LEDGER_PATH", Path(gettempdir()) / "fengtai-patrol-v2.sqlite3"))
        self.destination.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS entries (owner TEXT, item TEXT, checked TEXT, payload TEXT, PRIMARY KEY(owner,item));
                CREATE INDEX IF NOT EXISTS entries_by_date ON entries(owner,checked DESC);
                CREATE TABLE IF NOT EXISTS photos (owner TEXT, item TEXT, pos INTEGER, fmt TEXT, data BLOB, PRIMARY KEY(owner,item,pos));
                CREATE TABLE IF NOT EXISTS profiles (owner TEXT PRIMARY KEY, payload TEXT);
            """)

    @contextmanager
    def connect(self):
        db = sqlite3.connect(self.destination, timeout=12)
        try:
            with db:
                yield db
        finally:
            db.close()

    def store(self, owner, records):
        if not records:
            return
        with self.connect() as db:
            db.executemany("INSERT OR REPLACE INTO entries VALUES (?,?,?,?)", [
                (owner, record["id"], record["time"], json.dumps(record, ensure_ascii=False)) for record in records
            ])

    def store_field(self, owner, plan, row):
        tree = row.get("tree_id", "")
        key = "receipt_" + sha256(f"{plan['id']}|{row['road_id']}|{tree}".encode()).hexdigest()[:24]
        data = {k: row.get(k, "") for k in ("road_id", "road", "tree_id", "crew", "status", "location", "note", "time")}
        data.update(id=key, source="现场回执", plan=plan["id"], photo_count=len(row["photos"]))
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            previous = db.execute("SELECT coalesce(sum(length(data)),0) FROM photos WHERE owner=? AND item<>?", (owner, key)).fetchone()[0]
            saved_photos = previous + sum(len(blob) for _, blob in row["photos"]) <= 80 * 1024 * 1024
            if saved_photos:
                db.execute("DELETE FROM photos WHERE owner=? AND item=?", (owner, key))
                db.executemany("INSERT INTO photos VALUES (?,?,?,?,?)", [
                    (owner, key, i, fmt, blob) for i, (fmt, blob) in enumerate(row["photos"])])
            else:
                data["photo_count"] = db.execute("SELECT count(*) FROM photos WHERE owner=? AND item=?", (owner, key)).fetchone()[0]
            db.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?)", (owner, key, row["time"], json.dumps(data, ensure_ascii=False)))
            return saved_photos

    def restore(self, owner, records):
        with self.connect() as db:
            db.executemany("INSERT OR IGNORE INTO entries VALUES (?,?,?,?)", [
                (owner, record["id"], record["time"], json.dumps(record, ensure_ascii=False)) for record in records
            ])

    def records(self, owner, before=None, limit=-1):
        with self.connect() as db:
            clauses = "owner=?" if before is None else "owner=? AND checked<=?"
            params = (owner,) if before is None else (owner, before.isoformat(timespec="seconds"))
            rows = db.execute(f"SELECT payload FROM entries WHERE {clauses} ORDER BY checked DESC, item LIMIT ?", (*params, limit))
            return [json.loads(row[0]) for row in rows]

    def plan_records(self, owner, plan_id):
        with self.connect() as db:
            rows = db.execute("SELECT payload FROM entries WHERE owner=? AND json_extract(payload, '$.plan')=?",
                              (owner, plan_id))
            return [json.loads(row[0]) for row in rows]

    def images(self, owner, record_id):
        with self.connect() as db:
            return list(db.execute("SELECT fmt,data FROM photos WHERE owner=? AND item=? ORDER BY pos", (owner, record_id)))

    def profile(self, owner):
        with self.connect() as db:
            row = db.execute("SELECT payload FROM profiles WHERE owner=?", (owner,)).fetchone()
            return json.loads(row[0]) if row else None

    def update_profile(self, owner, data):
        with self.connect() as db:
            db.execute("INSERT OR REPLACE INTO profiles VALUES (?,?)", (owner, json.dumps(data, ensure_ascii=False)))


def status_observations(records):
    latest = {}
    for row in sorted(records, key=lambda item: item["time"], reverse=True):
        if row.get("source") != "历史处置":
            latest.setdefault((row["road_id"], row.get("tree_id", "")), row)
    groups = defaultdict(list)
    for row in latest.values():
        if row["status"] in RECENT_STATES[1:]:
            groups[row["road_id"]].append(row)
    active = {}
    for road_id, observations in groups.items():
        ordered = sorted(observations, key=lambda row: (row["status"] == "发现隐患", row["time"]), reverse=True)
        lead = ordered[0]
        active[road_id] = {"status": lead["status"], "time": lead["time"], "source": lead.get("source", "台账"),
                           "note": lead.get("note", ""), "tree_ids": [x["tree_id"] for x in ordered if x.get("tree_id")],
                           "tree_checks": [{"tree_id": x.get("tree_id", ""), "note": x.get("note", ""),
                                            "location": x.get("location", "")} for x in ordered[:5]]}
    return active


def clean_backup(records, segments, now):
    valid = []
    if not isinstance(records, list):
        return valid
    for row in records[:120]:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or len(row["id"]) > 72:
            continue
        road, status = row.get("road_id"), row.get("status")
        archived = row.get("source") == "历史处置"
        if not isinstance(road, str) or (road not in segments and not archived) or status not in RECENT_STATES:
            continue
        try:
            checked = recorded_time(row.get("time"))
        except (ValueError, TypeError):
            continue
        if checked <= now.isoformat(timespec="seconds"):
            record = {key: str(row.get(key) or "")[:300] for key in ("id", "road_id", "tree_id", "crew", "location", "note", "plan", "source")}
            name = segments[road]["map_name"] if road in segments else str(row.get("road") or "地点待核对")[:150]
            valid.append({**record, "road": name, "status": status, "time": checked, "photo_count": 0})
    return valid


def clean_profile(profile):
    if not isinstance(profile, dict):
        return None
    try:
        threshold = float(profile["threshold"])
        if not isfinite(threshold) or not 5 <= threshold <= 40:
            return None
        if type(profile["back"]) is not bool or not 1 <= int(profile["maximum"]) <= 200:
            return None
        if not 1 <= len(profile["teams"]) <= 10:
            return None
        teams = []
        for i, entry in enumerate(profile["teams"], 1):
            location = entry["start"]
            lat, lng = float(location["lat"]), float(location["lng"])
            minutes, speed = int(entry["minutes"]), int(entry["speed"])
            if not (-90 <= lat <= 90 and -180 <= lng <= 180 and 1 <= minutes <= 720 and 3 <= speed <= 65):
                return None
            teams.append({"id": f"team_{i}", "name": str(entry["name"])[:80], "start": {
                          "name": str(location["name"])[:120], "lat": lat, "lng": lng, "zoom": 15,
                          "source": "已保存的出发地"}, "minutes": minutes, "speed": speed})
    except (KeyError, ValueError, TypeError, OverflowError):
        return None
    return {"teams": teams, "maximum": int(profile["maximum"]), "back": profile["back"], "threshold": threshold}


MAX_IMPORT_ROWS = 60_000


def bounded_rows(rows):
    result = []
    for i, row in enumerate(rows):
        if i >= MAX_IMPORT_ROWS:
            raise ValueError("单次最多导入 60,000 行，请分批上传。")
        result.append(row)
    return result


def sheet_rows(contents, name):
    if name.lower().endswith(".xlsx"):
        book = load_workbook(io.BytesIO(contents), data_only=True, read_only=True, keep_links=False)
        try:
            for sheet in book:
                items = sheet.values
                for index, row in enumerate(items):
                    if index >= 40:
                        break
                    labels = {str(cell or "").strip().casefold() for cell in row}
                    has = lambda *keys: any(name.casefold() in labels for key in keys for name in HEADERS[key])
                    if has("time") and has("status") and has("road", "road_name", "filing"):
                        return list(row), bounded_rows(items), index + 2
        finally:
            book.close()
        raise ValueError("工作簿中未找到同时包含道路、记录时间和状态的表头。")
    try:
        content = contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        content = contents.decode("gb18030")
    reader = csv.reader(io.StringIO(content))
    return next(reader, []), bounded_rows(reader), 2


def import_records(contents, filename, segments, now):
    header, rows, first = sheet_rows(contents, filename)
    names = {str(label or "").strip().casefold(): i for i, label in enumerate(header)}
    fields = {key: next((names[name.casefold()] for name in aliases if name.casefold() in names), None)
              for key, aliases in HEADERS.items()}
    if fields["time"] is None or fields["status"] is None or all(fields[key] is None for key in ("road", "road_name", "filing")):
        raise ValueError("台账需要记录时间、结论，以及路段ID、道路名称或已关联备案号。")
    by_name, by_filing = defaultdict(set), defaultdict(set)
    for key, road in segments.items():
        if road["jurisdiction"] == "区外参照":
            continue
        for name in (road.get("name"), road.get("map_name")):
            if name:
                by_name[name.strip()].add(key)
        for ref in FILING_ID.findall(f"{road.get('broken_2023') or ''} {road.get('broken_2024') or ''}"):
            by_filing[ref.upper()].add(key)

    imported, unresolved = {}, []
    for i, row in enumerate(rows, first):
        if not any(value is not None and value != "" for value in row):
            continue

        def get(key):
            index = fields[key]
            return row[index] if index is not None and index < len(row) else None

        key = str(get("road") or "").strip().removesuffix(".0")
        location = str(get("road_name") or "").strip()
        filing = str(get("filing") or "").strip().upper()
        reason = ""
        if key not in segments or segments[key]["jurisdiction"] == "区外参照":
            matches = by_filing.get(filing, set())
            choices = set() if key else by_name.get(location, set())
            if not key and matches:
                choices = choices & matches if choices else matches
            if len(choices) == 1:
                key = next(iter(choices))
            elif len(choices) > 1 and get("lat") is not None and get("lng") is not None:
                try:
                    lat, lng = float(get("lat")), float(get("lng"))
                    if not (-90 <= lat <= 90 and -180 <= lng <= 180):
                        raise ValueError
                    near = sorted((distance(lat, lng, segments[k]["lat"], segments[k]["lng"]), k) for k in choices)
                    if near[0][0] <= .12 and near[1][0] - near[0][0] >= .02:
                        key = near[0][1]
                    else:
                        reason = "同名路段的坐标仍需核对"
                except (ValueError, TypeError):
                    reason = "坐标无效"
            else:
                reason = "同名道路请补路段ID或坐标" if choices else "未匹配到唯一的丰台路段"
        raw_status = str(get("status") or "").strip()
        historical_care = bool(filing and get("action"))
        status = STATUS.get(raw_status)
        if historical_care and not status:
            status = {"倒伏或折断": "发现隐患", "隐患或倾斜": "发现隐患", "状态待核": "需要复查",
                      "工程或维护": "正常", "车辆碰撞": "发现隐患"}.get(raw_status)
        missing_location = bool(reason)
        if historical_care and missing_location:
            unresolved.append({"行号": i, "道路": location or str(get("location") or ""), "原因": reason})
            key, reason = "", ""
        if not reason and not status:
            reason = "无法识别结论，请参考模板中的状态"
        try:
            checked = recorded_time((get("published") or get("time")) if historical_care else get("time"))
            if checked > now.isoformat(timespec="seconds"):
                reason = reason or "记录时间晚于当前时间"
        except (ValueError, TypeError):
            reason = reason or "记录时间无法读取"
        if reason:
            unresolved.append({"行号": i, "道路": location or key, "原因": reason})
            continue
        raw_id = get("tree")
        tree = (str(int(raw_id)) if isinstance(raw_id, float) and raw_id.is_integer() else str(raw_id or "")).strip()[:80]
        note = str(get("note") or "").strip()[:300]
        if historical_care:
            note = " · ".join(filter(None, [filing, raw_status, str(get("action")), note]))[:300]
        identity = f"filing|{filing}" if historical_care else f"{key}|{tree}|{checked}|{status}|{note}"
        identifier = "import_" + sha256(identity.encode()).hexdigest()[:24]
        road_name = segments[key]["map_name"] if key else location or str(get("location") or "地点待核对")
        imported[identifier] = {"id": identifier, "road_id": key, "road": road_name[:150], "tree_id": tree,
                                "status": status, "time": checked, "note": note, "photo_count": 0,
                                "source": "历史处置" if historical_care else "导入台账"}
    return list(imported.values()), unresolved
