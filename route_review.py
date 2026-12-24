"""Compare one crew's route without taking tasks from another crew."""

from dispatch import planned_leg


def minutes_used(crew):
    return crew["used"] + crew["return_minutes"]


def highest_level(ranked):
    return "P1" if any(task["level"] == "P1" for task in ranked) else (ranked[0]["level"] if ranked else "")


def coverage(ranked, crews):
    level = highest_level(ranked)
    stops = [stop for crew in crews for stop in crew["stops"]]
    total = sum(task["level"] == level for task in ranked)
    assigned = sum(task["level"] == level for task in stops)
    used = sum(minutes_used(crew) for crew in crews)
    available = sum(crew["budget"] for crew in crews)
    return {"level": level, "total": total, "covered": assigned, "uncovered": total - assigned,
            "count": len(stops), "used": used, "available": available,
            "coverage": 100 * assigned / total if total else None,
            "utilization": 100 * used / available if available else None}


def point(task):
    return task["road"]["lat"], task["road"]["lng"]


def schedule_route(crew, stops, return_to_base):
    total_km, used = 0.0, 0
    current = crew["base"]
    schedule = []
    for task in stops:
        km, leg = planned_leg(current, point(task), crew["speed"])
        arrival = used + leg
        used = arrival + task["inspection"]
        total_km += km
        schedule.append({**task, "leg": leg, "arrival": arrival, "finish": used})
        current = point(task)
    back_km, back = planned_leg(current, crew["base"], crew["speed"]) if return_to_base else (0, 0)
    return {**crew, "stops": schedule, "used": used, "return_minutes": back,
            "km": total_km, "return_km": back_km, "point": current}


def leg_minutes(a, b, speed):
    return planned_leg(a, b, speed)[1] if b is not None else 0


def reorder_crew(crew, return_to_base):
    """Shorten the path with improving reversals inside one priority at a time."""
    stops = list(crew["stops"])
    destination = crew["base"] if return_to_base else None
    for _ in range(len(stops)):
        best = (0, 0, 0)
        for left in range(1, len(stops) - 1):
            a, b = point(stops[left - 1]), point(stops[left])
            for right in range(left + 1, len(stops)):
                if stops[right]["level"] != stops[left]["level"]:
                    break
                c = point(stops[right])
                d = point(stops[right + 1]) if right + 1 < len(stops) else destination
                new = leg_minutes(a, c, crew["speed"]) + leg_minutes(b, d, crew["speed"])
                old = leg_minutes(a, b, crew["speed"]) + leg_minutes(c, d, crew["speed"])
                best = min(best, (new - old, left, right))
        if best[0] >= 0:
            break
        _, left, right = best
        stops[left:right + 1] = reversed(stops[left:right + 1])
    adjusted = schedule_route(crew, stops, return_to_base)
    return adjusted if minutes_used(adjusted) <= minutes_used(crew) else crew


def supplemental_routes(crew, ranked, crews, maximum, return_to_base):
    """Fit one unassigned highest-priority road into the adjusted order."""
    occupied = {stop["id"] for team in crews for stop in team["stops"]}
    if len(occupied) >= maximum:
        return {}
    level = highest_level(ranked)
    # Add at the start or within the highest-priority block, keeping the first task fixed.
    stops = crew["stops"]
    if stops and stops[0]["level"] != level:
        return {}
    end_of_priority_block = next((index for index, stop in enumerate(stops) if stop["level"] != level), len(stops))
    positions = range(1, end_of_priority_block + 1) if stops else [0]
    candidates = {}
    for task in ranked:
        if task["level"] != level or task["id"] in occupied:
            continue
        if minutes_used(crew) + task["inspection"] > crew["budget"]:
            continue
        best = min((schedule_route(crew, [*stops[:i], task, *stops[i:]], return_to_base) for i in positions),
                   key=minutes_used)
        if minutes_used(best) <= crew["budget"]:
            candidates[task["id"]] = {"task": task, "crew": best}
        if len(candidates) == 30:
            break
    return candidates


def adopt_route(plan, revised):
    crews = [revised if crew["id"] == revised["id"] else crew for crew in plan["crews"]]
    occupied = {task["id"] for crew in crews for task in crew["stops"]}
    return {**plan, "crews": crews, "assigned": len(occupied),
            "unassigned": [task for task in plan["unassigned"] if task["id"] not in occupied]}
