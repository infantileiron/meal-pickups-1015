from .availability import minute_for, CATEGORIES, amount, blackout_overlaps, distance, number, remaining, span, valid_policy


def evaluate(query, records, policy, context):
    aliases, per_channel = valid_policy(policy)
    text = query.get("text", "")
    if not isinstance(text, str) or not 1 <= len(text.strip()) <= 40:
        raise ValueError("text must name a pickup category")
    term = text.strip().casefold()
    categories = [term] if term in CATEGORIES else aliases.get(term, [])
    x = number(query.get("x_km"), -50, 50, "x_km")
    y = number(query.get("y_km"), -50, 50, "y_km")
    radius = number(query.get("radius_km", 3), .1, 30, "radius_km")
    start, end = span(query.get("start"), query.get("end"))
    now = minute_for(query, context)
    quantity = amount(query.get("quantity", 1))
    limit = query.get("limit", 8)
    if type(limit) is not int or not 1 <= limit <= 25:
        raise ValueError("limit must be a 1–25 integer")
    rows = [row for row in records if not blackout_overlaps(policy, row["shop"], row["start"], row["end"])]
    locations = {row["id"]: distance(x, y, row) for row in rows}
    timing = {row["id"]: max(0, min(end, row["end"]) - max(start, now, row["start"])) for row in rows}
    channels = {
        "category": sorted((row for row in rows if row["category"] in categories),
                           key=lambda row: (categories.index(row["category"]), locations[row["id"]], row["id"])),
        "nearby": sorted((row for row in rows if locations[row["id"]] <= radius),
                         key=lambda row: (locations[row["id"]], row["id"])),
        "time": sorted((row for row in rows if timing[row["id"]] > 0),
                       key=lambda row: (-timing[row["id"]], locations[row["id"]], row["id"])),
    }
    traced = {}
    for channel, selected in channels.items():
        for row in selected[:per_channel]:
            traced.setdefault(row["id"], []).append(channel)
    ranked = []
    for row in rows:
        identity = row["id"]
        if (identity not in traced or row["category"] not in categories or locations[identity] > radius
                or timing[identity] <= 0 or remaining(row) < quantity):
            continue
        ranked.append({"id": identity, "shop": row["shop"], "category": row["category"],
                       "pickup_from": max(start, now, row["start"]), "pickup_until": min(end, row["end"]),
                       "distance_km": round(locations[identity], 3), "pickup_units": remaining(row),
                       "recall_channels": traced[identity]})
    ranked.sort(key=lambda row: (categories.index(row["category"]), row["distance_km"], row["pickup_from"], row["id"]))
    return {"items": ranked[:limit], "metadata": {"blocked_windows": len(records) - len(rows),
            "recall_sizes": {name: min(len(results), per_channel) for name, results in channels.items()}}}
