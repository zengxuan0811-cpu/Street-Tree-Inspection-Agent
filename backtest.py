"""Compare pre-warning plans against independently timestamped, later public cases."""

from datetime import datetime

from dispatch import allocate, distance, historical_evidence, rank_roads, scoped_roads


def review_plans(plan, ranked):
    crews = plan["crews"]
    # Both methods use the same roads, travel estimates, resources and allocator.
    near = {task["id"]: min(distance(crew["start"]["lat"], crew["start"]["lng"], task["road"]["lat"], task["road"]["lng"])
                            for crew in crews) for task in ranked}
    baseline = sorted(ranked, key=lambda task: (-len(task["filings"]), near[task["id"]], task["id"]))
    multivariate = sorted(ranked, key=lambda task: (-task["score"], near[task["id"]], task["id"]))
    args = crews, plan["maximum"], plan["window"], plan["return_to_base"]
    out = {}
    for name, order in (("历史工单数排序", baseline), ("多源风险排序", multivariate)):
        assigned, _ = allocate(order, *args)
        out[name] = ({task["id"]: task["finish"] for crew in assigned for task in crew["stops"]},
                     {task["id"]: rank for rank, task in enumerate(order, 1)})
    return out


def warning_chain_end(warning_id, warnings):
    current = warnings.get(warning_id)
    if not current or not current["valid_until"]:
        return None
    while True:
        successors = [entry for entry in warnings.values() if entry["kind"] == current["kind"]
                      and entry["coverage"] == current["coverage"] and entry["issued_at"] == current["valid_until"]
                      and entry["valid_until"] and entry["valid_until"] > current["valid_until"]]
        if not successors:
            return datetime.fromisoformat(current["valid_until"])
        current = max(successors, key=lambda entry: entry["valid_until"])


def evaluate(plan, events, catalog):
    cutoff = plan["weather"]["evidence_at"]
    decision = plan["at"]
    warning_id = plan["weather"]["id"]
    valid_until = warning_chain_end(warning_id, catalog["warnings"])
    filings = catalog["filings"]
    universe = scoped_roads(catalog["segments"], cutoff=cutoff, historical=True)
    center = plan.get("scope_center")
    roads = scoped_roads(universe, center, plan.get("scope_radius", 0)) if center else universe
    ids = roads.keys()
    cases, excluded = [], []
    for event in events:
        filing = filings.get(event["id"], {})
        if event["date"] != decision.date().isoformat() or not filing.get("published_at") or "风" not in (filing.get("weather") or ""):
            continue
        if datetime.fromisoformat(filing["published_at"]) <= cutoff:
            continue
        if not event["at"]:
            excluded.append(event["id"])
            continue
        when = datetime.fromisoformat(event["at"])
        if when <= decision or valid_until is None or when > valid_until or not (set(event["roads"]) & ids):
            continue
        cases.append({**event, "when": when, "minutes": (when - decision).total_seconds() / 60,
                      "eligible_roads": set(event["roads"]) & ids})
    if not cases:
        return cases, excluded, []
    # Rebuild rather than using a supplied ranking or historical street-view counts of unknown date.
    observed, density, _ = historical_evidence(universe, filings, cutoff)
    roads = {key: {**road, "tree_points": 0} for key, road in roads.items()}
    weather = {**plan["weather"]}
    archived = catalog["warnings"][warning_id].get("forecast_archived_at")
    if not archived or datetime.fromisoformat(archived) > cutoff:
        weather["max_gust_mps"] = None
    ranked = rank_roads(roads, observed, density, filings, {}, {}, weather)
    rows = []
    candidates = set().union(*(case["eligible_roads"] for case in cases))
    for name, (by_road, ranks) in review_plans(plan, ranked).items():
        hit = [case for case in cases if case["eligible_roads"] & by_road.keys()]
        before = [case for case in hit if any(by_road[id_] <= case["minutes"] for id_ in case["eligible_roads"] & by_road.keys())]
        first = min((ranks[road_id] for road_id in candidates if road_id in ranks), default=None)
        rows.append({"方案": name, "候选路段最靠前排名": first, "排入路段": len(by_road), "覆盖候选片区的事件": f"{len(hit)} / {len(cases)}",
                     "事发前预计完成检查的事件": f"{len(before)} / {len(cases)}"})
    return cases, excluded, rows
