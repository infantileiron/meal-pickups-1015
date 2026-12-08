from .availability import minute_for, TICKET, amount, blackout_overlaps, distance, number, remaining, valid_blackout, valid_policy


def _by_id(records, identity):
    row = next((entry for entry in records if entry["id"] == identity), None)
    if row is None:
        raise ValueError("unknown pickup window")
    return row


def _ensure_arrival(row, quantity, policy, now):
    if now >= row["end"] or blackout_overlaps(policy, row["shop"], row["start"], row["end"]):
        raise ValueError("pickup window closed")
    if remaining(row) < quantity:
        raise ValueError("pickup window does not have enough units")


def apply(command, payload, records, policy, context):
    valid_policy(policy)
    if command == "blackout_shop":
        closure = valid_blackout(payload)
        if closure["shop"] not in {row["shop"] for row in records}:
            raise ValueError("unknown pickup shop")
        updated = {**policy, "blackouts": list(policy["blackouts"])}
        if closure not in updated["blackouts"]:
            updated["blackouts"].append(dict(closure))
        valid_policy(updated)
        impacted = [booking["ticket"] for row in records if row["shop"] == closure["shop"]
                    and row["start"] < closure["end"] and closure["start"] < row["end"]
                    for booking in row["bookings"]]
        return {"policy": updated, "response": {"affected_tickets": sorted(impacted)}}
    if command not in ("reserve_pickup", "transfer_pickup"):
        raise ValueError("unknown pickup command")
    ticket = payload.get("ticket")
    if not isinstance(ticket, str) or not TICKET.fullmatch(ticket):
        raise ValueError("invalid reservation ticket")
    owners = [(row, booking) for row in records for booking in row["bookings"] if booking["ticket"] == ticket]
    if len(owners) > 1:
        raise ValueError("reservation appears in multiple windows")
    now = minute_for(payload, context)
    if command == "reserve_pickup":
        row = _by_id(records, payload.get("id"))
        wanted = amount(payload.get("quantity"))
        if owners:
            if owners[0][0]["id"] == row["id"] and owners[0][1]["quantity"] == wanted:
                return {"response": {"ticket": ticket, "id": row["id"], "status": "already_reserved"}}
            raise ValueError("ticket already holds a different pickup")
        _ensure_arrival(row, wanted, policy, now)
        booking = {"ticket": ticket, "quantity": wanted}
        return {"changes": [{**row, "bookings": [*row["bookings"], booking]}],
                "response": {"id": row["id"], "status": "reserved", **booking}}
    if not owners:
        raise ValueError("unknown pickup reservation")
    source, booking = owners[0]
    if source["id"] != payload.get("from"):
        raise ValueError("reservation no longer belongs to source window")
    if not blackout_overlaps(policy, source["shop"], source["start"], source["end"]):
        raise ValueError("source window is still running")
    target = _by_id(records, payload.get("to"))
    if target["id"] == source["id"] or target["category"] != source["category"]:
        raise ValueError("destination must be a different window of the same category")
    tolerance = number(payload.get("max_extra_km", 3), .1, 15, "max_extra_km")
    if distance(source["x_km"], source["y_km"], target) > tolerance or abs(target["start"] - source["start"]) > 90:
        raise ValueError("destination is too far from the original appointment")
    _ensure_arrival(target, booking["quantity"], policy, now)
    return {"changes": [{**source, "bookings": [item for item in source["bookings"] if item["ticket"] != ticket]},
                        {**target, "bookings": [*target["bookings"], booking]}],
            "response": {"from": source["id"], "to": target["id"], "status": "transferred", **booking}}
