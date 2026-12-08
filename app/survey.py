from collections import defaultdict

from app import policies, releases
from app.domain.availability import blackout_overlaps, remaining
from app.errors import BusinessError
from app.inventory import rows_at_head
from app.jsoncodec import integer


def estimate(db, sample_size=200, seed=0):
    size = integer(sample_size, "sample_size", 1, 2000)
    integer(seed, "seed", 0, 2**31 - 1)
    current = releases.active(db)
    if current is None:
        raise BusinessError("Publish a catalog before surveying")
    policy = policies.get(db, current["revision"])
    population = rows_at_head(db)
    selected = population[:size]
    by_shop = defaultdict(lambda: {"sampled": 0, "available": 0})
    available = 0
    for _, _, row in selected:
        counts = by_shop[row["shop"]]
        counts["sampled"] += 1
        if (not blackout_overlaps(policy, row["shop"], row["start"], row["end"])
                and remaining(row) >= 1):
            counts["available"] += 1
            available += 1
    shops = {}
    for shop, counts in sorted(by_shop.items()):
        shops[shop] = {
            **counts,
            "share": round(counts["available"] / counts["sampled"], 6)
            if counts["sampled"] else None,
        }
    return {
        "generation": current["generation"],
        "sample_size": len(selected),
        "available": available,
        "share": round(available / len(selected), 6) if selected else None,
        "by_shop": shops,
        "seed": seed,
    }
