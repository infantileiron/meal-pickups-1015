import math
import re


CATEGORIES = {"bread", "wholegrain", "pastry"}
OFFER_ID = re.compile(r"MP-[0-9]{2,8}")
TICKET = re.compile(r"[A-Z0-9-]{2,36}")


def span(start, end):
    if type(start) is not int or type(end) is not int or not 0 <= start < end <= 1440:
        raise ValueError("times must be increasing absolute minutes within the pickup day")
    return start, end


def minute_for(query, context, default=0):
    inherited = context.get("minute")
    minute = query.get("minute", inherited if inherited is not None else default)
    if type(minute) is not int or not 0 <= minute < 1440:
        raise ValueError("minute must be a same-day observation time")
    return minute


def number(value, lower, upper, name):
    if type(value) not in (int, float) or not lower <= value <= upper or not math.isfinite(value):
        raise ValueError(f"{name} outside configured range")
    return value


def amount(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise ValueError("quantity must be a 1–100 integer")
    return value


def blackout_overlaps(policy, shop, start, end):
    return any(closure["shop"] == shop and closure["start"] < end and start < closure["end"]
               for closure in policy["blackouts"])


def remaining(row):
    return row["capacity"] - sum(booking["quantity"] for booking in row["bookings"])


def distance(x, y, row):
    return math.hypot(x - row["x_km"], y - row["y_km"])


def valid_policy(policy):
    aliases, limit, closures = policy.get("category_aliases"), policy.get("recall_limit"), policy.get("blackouts")
    if not isinstance(aliases, dict) or len(aliases) > 100:
        raise ValueError("category_aliases must be a bounded mapping")
    for key, values in aliases.items():
        if (not isinstance(key, str) or not key.strip() or key in CATEGORIES
                or not isinstance(values, list) or not values
                or any(not isinstance(value, str) or value not in CATEGORIES for value in values)
                or len(set(values)) != len(values)):
            raise ValueError("invalid category alias")
    if type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("recall limit must be a 1–100 integer")
    if not isinstance(closures, list) or len(closures) > 1000:
        raise ValueError("blackouts must be a bounded list")
    for closure in closures:
        valid_blackout(closure)
    return aliases, limit


def valid_blackout(closure):
    if not isinstance(closure, dict) or set(closure) != {"shop", "start", "end", "reason"}:
        raise ValueError("blackout requires a store, interval, and reason")
    span(closure["start"], closure["end"])
    for name in ("shop", "reason"):
        if not isinstance(closure[name], str) or not 1 <= len(closure[name].strip()) <= 120:
            raise ValueError(f"invalid blackout {name}")
    return closure
