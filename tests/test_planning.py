import unittest
from datetime import datetime, timedelta

from backtest import review_plans
from dispatch import allocate
from forecast import forecast_samples, pre_wind_window
from paperwork import crew_package, crew_sheet, parse_crew_package
from presentation import network_budget
from route_review import coverage, route_snapshot_key


def hourly_record(start, gusts):
    times = [(start + timedelta(hours=index)).isoformat(timespec="minutes") for index in range(len(gusts))]
    return [{"latitude": 39.85, "longitude": 116.30,
             "hourly": {"time": times, "wind_gusts_10m": gusts}}]


def task(task_id, level, lat=39.86, lng=116.31):
    return {"id": task_id, "level": level, "inspection": 10,
            "road": {"map_name": task_id, "lat": lat, "lng": lng}}


def crew(stops, budget=180, used=0, return_minutes=0):
    return {"id": "team_1", "stops": stops, "budget": budget,
            "used": used, "return_minutes": return_minutes}


class PreWindWindowTests(unittest.TestCase):
    def test_current_hour_hit_uses_emergency_allocation(self):
        now = datetime(2026, 12, 28, 14, 46)
        raw = hourly_record(datetime(2026, 12, 28, 15), [6.0, 3.0, 2.0])
        sample = forecast_samples(raw, [(39.85, 116.30)], now, 2, 5.0)[0]

        self.assertEqual(sample["first_wind"], datetime(2026, 12, 28, 14, 0))
        minutes, emergency = pre_wind_window(sample["first_wind"], now)
        self.assertEqual(minutes, 0)
        self.assertTrue(emergency)

        teams = [{"id": "team_1", "name": "巡检组 1", "speed": 25, "minutes": 180,
                  "start": {"lat": 39.8487, "lng": 116.2986}}]
        allocated, unassigned = allocate([task("road-a", "优先")], teams, 30, None, True)
        self.assertEqual(allocated[0]["budget"], 180)
        self.assertEqual(len(allocated[0]["stops"]), 1)
        self.assertEqual(unassigned, [])

    def test_future_active_hour_keeps_pre_wind_window(self):
        now = datetime(2026, 12, 28, 14, 46)
        raw = hourly_record(datetime(2026, 12, 28, 15), [3.0, 6.0, 2.0])
        sample = forecast_samples(raw, [(39.85, 116.30)], now, 2, 5.0)[0]

        self.assertEqual(sample["first_wind"], datetime(2026, 12, 28, 15, 0))
        self.assertEqual(pre_wind_window(sample["first_wind"], now), (14, False))

    def test_no_active_hour_has_no_window_or_emergency(self):
        self.assertEqual(pre_wind_window(None, datetime(2026, 12, 28, 14, 46)), (None, False))


class CoverageTests(unittest.TestCase):
    def test_lower_tier_is_not_promoted_to_primary_coverage(self):
        ranked = [task("road-a", "较高")] + [task(f"road-{index}", "常规") for index in range(9)]
        stops = [task("road-a", "较高"), task("road-1", "常规"), task("road-2", "常规")]

        stats = coverage(ranked, [crew(stops, used=30)])

        self.assertEqual(stats["level"], "较高")
        self.assertEqual(stats["coverage"], 100.0)
        self.assertEqual(stats["overall_coverage"], 30.0)
        self.assertEqual(stats["count"], 3)
        self.assertEqual(stats["ranked_total"], 10)
        self.assertIsNone(stats["primary_level"])
        self.assertIsNone(stats["primary_coverage"])
        self.assertEqual([(tier["level"], tier["covered"], tier["total"]) for tier in stats["tiers"]],
                         [("较高", 1, 1), ("常规", 2, 9)])

    def test_primary_coverage_is_fixed_to_top_tier(self):
        ranked = [task("p1-a", "P1"), task("p1-b", "P1"), task("p2", "P2"), task("p4-a", "P4"), task("p4-b", "P4")]
        stops = [task("p1-a", "P1"), task("p4-a", "P4")]

        stats = coverage(ranked, [crew(stops, used=20)])

        self.assertEqual(stats["level"], "P1")
        self.assertEqual(stats["coverage"], 50.0)
        self.assertEqual(stats["primary_level"], "P1")
        self.assertEqual(stats["primary_coverage"], 50.0)
        self.assertEqual(stats["primary_covered"], 1)
        self.assertEqual(stats["primary_total"], 2)
        self.assertEqual(stats["overall_coverage"], 40.0)
        self.assertEqual([tier["level"] for tier in stats["tiers"]], ["P1", "P2", "P4"])


class PaperworkModeTests(unittest.TestCase):
    def test_emergency_flag_round_trips_and_marks_crew_sheet(self):
        plan = {"id": "abcdef0123", "historical": False, "simulated": False, "emergency": True,
                "area": "丰台全区", "at": datetime(2026, 12, 28, 15, 10), "return_to_base": True,
                "weather": {"title": "在线阵风预报", "first_wind": datetime(2026, 12, 28, 15, 0)}}
        crew_data = {"id": "team_1", "name": "巡检组 1", "start": {"lat": 39.85, "lng": 116.30, "name": "丰台站"},
                     "budget": 180, "used": 0, "return_minutes": 0, "stops": []}

        package_crew = {**crew_data, "stops": [{"id": "road-1", "checks": ["检查树身"]}]}
        parsed = parse_crew_package(crew_package(plan, package_crew), {"road-1": {"jurisdiction": "区内"}})
        self.assertTrue(parsed["emergency"])
        sheet = crew_sheet(plan, crew_data)
        self.assertIn("应急响应", sheet)
        self.assertIn("大风时段已开始，按应急响应排程", sheet)
        self.assertIn("核验风况、道路管制", sheet)


class ReviewAndRouteTests(unittest.TestCase):
    def test_review_breaks_both_score_ties_by_distance_then_id(self):
        tasks = [task("a-far", "P1", lat=39.96), task("z-near", "P1", lat=39.85), task("y-near", "P1", lat=39.85)]
        for row in tasks:
            row.update(score=20, filings=[])
        plan = {"crews": [{"id": "team_1", "name": "甲组", "start": {"lat": 39.85, "lng": 116.30},
                           "speed": 25, "minutes": 180}], "maximum": 1, "window": None, "return_to_base": True}
        for assigned, ranks in review_plans(plan, tasks).values():
            self.assertEqual(list(assigned), ["y-near"])
            self.assertEqual(list(ranks), ["y-near", "z-near", "a-far"])

    def test_network_budget_rounds_each_leg_and_declines_incomplete_paths(self):
        schedule = {**crew([task("a", "优先")], budget=18), "speed": 25}
        legs = [{"road_km": .64, "snap_km": .1}, {"road_km": 2.1, "snap_km": .18}]
        self.assertEqual(network_budget(schedule, legs), {"travel": 8, "inspection": 10, "total": 18, "remaining": 0})
        self.assertIsNone(network_budget(schedule, [legs[0], None]))

    def test_route_map_identity_changes_with_order_or_added_stop(self):
        a, b = task("a", "P1"), task("b", "P1")
        self.assertNotEqual(route_snapshot_key([crew([a, b])]), route_snapshot_key([crew([b, a])]))
        self.assertNotEqual(route_snapshot_key([crew([a])]), route_snapshot_key([crew([a, b])]))


if __name__ == "__main__":
    unittest.main()
