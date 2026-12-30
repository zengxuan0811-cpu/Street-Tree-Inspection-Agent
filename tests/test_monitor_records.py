from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from map_layers import layer_geometry
from patrol_monitor import imminent_example, map_overview, monitor_snapshot
from patrol_records import Ledger, import_records, status_observations


AT = datetime(2026, 9, 30, 8, 10)
POINTS = ((39.85, 116.12), (39.85, 116.35))
ROADS = {
    key: {"lat": lat, "lng": lng, "name": label, "map_name": label, "jurisdiction": "区内",
          "geometry": {"type": "LineString", "coordinates": [[lng, lat], [lng + .01, lat]]},
          "road_class": "residential", "road_label": "支路", "length_m": 200, "environment": ""}
    for key, label, (lat, lng) in zip(("west", "east"), ("西路", "东路"), POINTS)
}


class MonitorTests(unittest.TestCase):
    def test_only_threshold_hit_roads_appear_on_impact_map(self):
        weather = imminent_example(POINTS, AT, 24)
        outcome = monitor_snapshot(ROADS, weather, POINTS, AT, AT, 24, 13.9)
        self.assertEqual(outcome["stage"], "alert")
        self.assertEqual(outcome["lead"], 50)
        self.assertEqual(outcome["affected"], {"east"})
        points, lines = map_overview(outcome, ROADS)
        self.assertEqual({cell["tone"] for cell in points}, {"active", "quiet"})
        self.assertEqual(lines["coordinates"], [ROADS["east"]["geometry"]["coordinates"]])
        quiet = monitor_snapshot(ROADS, weather, POINTS, AT, AT, 24, 22)
        self.assertEqual(quiet["stage"], "clear")

    def test_missing_forecast_is_excluded_and_existing_wind_has_its_own_stage(self):
        weather = imminent_example(POINTS, AT, 24)
        weather[1]["hourly"]["wind_gusts_10m"][-1] = None
        gap = monitor_snapshot(ROADS, weather, POINTS, AT, AT, 24, 13.9)
        self.assertEqual(gap["missing"], 1)
        self.assertEqual(gap["affected"], set())
        self.assertEqual(gap["stage"], "partial")
        self.assertIsNone(gap["expected"])
        started = monitor_snapshot(ROADS, imminent_example(POINTS, AT, 24), POINTS,
                                  AT + timedelta(minutes=55), AT, 23, 13.9)
        self.assertEqual(started["stage"], "current")
        self.assertNotEqual(started["key"], gap["key"])
        self.assertEqual(monitor_snapshot(ROADS, [], POINTS, AT, AT, 24, 13.9)["stage"], "unavailable")


class RecordsTests(unittest.TestCase):
    def test_same_road_different_tree_keeps_unresolved_record(self):
        source = ("路段ID,树号,记录时间,检查结论,检查事项\n"
                  "east,T-01,2026-09-10 09:00,需要复查,树冠枯枝\n"
                  "east,T-02,2026-09-11 08:00,发现隐患,根盘起拱\n"
                  "east,T-01,2026-09-12 08:00,正常,已复查\n"
                  "???,Z,2026-09-12 08:00,正常,未知路段\n")
        rows, rejected = import_records(source.encode(), "巡检.csv", ROADS, AT)
        self.assertEqual(len(rejected), 1)
        findings = status_observations(rows)
        self.assertEqual(findings["east"]["tree_ids"], ["T-02"])
        self.assertIn("根盘起拱", findings["east"]["tree_checks"][0]["note"])

    def test_field_photos_and_next_round_findings_share_workspace(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "workspace.sqlite"
            operator, phone = Ledger(path), Ledger(path)
            check = {"road_id": "east", "road": "东路", "tree_id": "T-02", "crew": "一组", "status": "发现隐患",
                     "location": "树池", "note": "风前待复查", "time": AT.isoformat(), "photos": [("jpg", b"fixture")]}
            self.assertTrue(phone.store_field("assigned", {"id": "p"}, check))
            self.assertEqual(operator.records("different"), [])
            record, = operator.records("assigned")
            self.assertEqual(record["tree_id"], "T-02")
            self.assertEqual(operator.images("assigned", record["id"]), check["photos"])
            self.assertEqual(operator.records("assigned", before=AT - timedelta(minutes=1)), [])
            self.assertIn("east", status_observations(operator.records("assigned")))

    def test_completed_incident_can_count_in_archive_without_routing_to_an_unknown_road(self):
        source = ("备案号,OSM道路,处置地点,备案日期,事件类别,处置方式\n"
                  "FT2024-001,未知,登记地点,2024-05-01,倒伏或折断,伐除\n")
        rows, unresolved = import_records(source.encode(), "备案.csv", ROADS, AT)
        self.assertEqual(len(unresolved), 1)
        self.assertEqual(rows[0]["road_id"], "")
        self.assertEqual(rows[0]["road"], "未知")
        self.assertEqual(status_observations(rows), {})


class LayerTests(unittest.TestCase):
    def test_imports_wgs84_map_shapes(self):
        file = b"""<kml><Placemark><Point><coordinates>116.3,39.8,0</coordinates></Point></Placemark></kml>"""
        layer = layer_geometry(file, "schools.kml")
        self.assertEqual(layer["features"][0]["geometry"]["coordinates"], [116.3, 39.8])
        with self.assertRaises(ValueError):
            layer_geometry(b'{"type":"Point","coordinates":[116300,39.8]}', "non_wgs.geojson")
