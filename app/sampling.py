"""分层随机抽样与无偏比例估计（不依赖存储，纯函数便于单测）。

五家门店窗口数相差五倍时，对总体做简单随机抽样会让最小门店频繁一次也抽不中，
门店口径也随之系统性偏高或偏低。这里把门店作为层（stratum），按各层窗口数
比例分配 200 个样本，并保证每层至少抽到一个窗口；总体估计用各层规模加权，
因此对不等比例分层仍然无偏。

同一个 (版本, seed, sample_size) 的输入产生完全相同的样本，保证抽查可复现。
"""

from dataclasses import dataclass
import random


@dataclass(frozen=True)
class Window:
    """一版内一个不可变的领取窗口。available 已在发布时按闭店策略与余量算好。"""

    id: str
    shop: str
    available: bool


@dataclass(frozen=True)
class Frame:
    """一次发布冻结下来的完整抽样框：抽查全程只引用这一版。"""

    generation: int
    checksum: str
    windows: tuple  # tuple[Window, ...]

    def shop_windows(self):
        grouped = {}
        for index, window in enumerate(self.windows):
            grouped.setdefault(window.shop, []).append(index)
        return grouped


def proportional_allocation(shop_sizes, sample_size):
    """按门店窗口数比例分配样本，每层至少 1 个（样本容得下时），余数按最大余数法补。

    返回 {shop: n}，n 不超过该层窗口数；样本数超过总体时收敛到总体规模。
    """

    if sample_size <= 0:
        raise ValueError("sample_size must be positive")
    total = sum(shop_sizes.values())
    if total == 0:
        return {}
    target = min(sample_size, total)
    shops = sorted(shop_sizes)
    # 门店数可能多于样本数：只给规模最大的 target 家保底一个名额。
    guaranteed = set(sorted(shops, key=lambda shop: shop_sizes[shop], reverse=True)[:target])
    quotas = {shop: target * shop_sizes[shop] / total for shop in shops}
    allocation = {shop: (1 if shop in guaranteed else 0) for shop in shops}
    # 先按比例铺整数部分（含保底），再把剩余名额按小数部分从大到小补。
    for shop in shops:
        allocation[shop] = max(allocation[shop], int(quotas[shop]))
    ranked = sorted(shops, key=lambda shop: (quotas[shop] - int(quotas[shop]),
                                             shop_sizes[shop], shop), reverse=True)
    cursor = 0
    while sum(allocation.values()) < target:
        shop = ranked[cursor % len(shops)]
        cursor += 1
        if allocation[shop] < shop_sizes[shop]:
            allocation[shop] += 1
    return allocation


def _layer_rng(seed, shop_order, shop):
    # 每层独立派生随机源：新增/删减其他门店不会改变本层的抽取序列。
    return random.Random(f"survey:{seed}:{shop_order.index(shop)}")


def draw_sample(frame, sample_size, seed):
    """在冻结版本内按层做不放回简单随机抽样，返回抽样结果与每层统计。"""

    if not isinstance(seed, int) or seed < 0:
        raise ValueError("seed must be a non-negative integer")
    grouped = frame.shop_windows()
    shop_order = sorted(grouped)
    shop_sizes = {shop: len(grouped[shop]) for shop in shop_order}
    allocation = proportional_allocation(shop_sizes, sample_size)

    picked = []
    by_shop = {}
    for shop in shop_order:
        indexes = grouped[shop]
        rng = _layer_rng(seed, shop_order, shop)
        chosen = sorted(rng.sample(indexes, allocation[shop]))
        sampled = len(chosen)
        available = sum(1 for position in chosen if frame.windows[position].available)
        by_shop[shop] = {
            "sampled": sampled,
            "available": available,
            "population": shop_sizes[shop],
            "share": round(available / sampled, 6) if sampled else None,
        }
        picked.extend(frame.windows[position] for position in chosen)
    return picked, by_shop, shop_sizes


def _weighted_share(by_shop, shop_sizes):
    total = sum(shop_sizes.values())
    if total == 0:
        return None
    return round(sum(by_shop[shop]["share"] * shop_sizes[shop] for shop in shop_sizes) / total, 6)


def estimate(frame, sample_size=200, seed=0):
    """返回全区可领比例（按门店窗口数加权的无偏估计）与样本中比例最低的门店。"""

    picked, by_shop, shop_sizes = draw_sample(frame, sample_size, seed)
    observed = [shop for shop, stats in by_shop.items() if stats["sampled"]]
    lowest_shop = min(observed, key=lambda shop: (by_shop[shop]["share"], shop))
    return {
        "generation": frame.generation,
        "checksum": frame.checksum,
        "sample_size": len(picked),
        "population_size": sum(shop_sizes.values()),
        "available": sum(stats["available"] for stats in by_shop.values()),
        # 层内比例按层规模加权：每层抽样比例不同，简单平均会有偏。
        "share": _weighted_share(by_shop, shop_sizes),
        "lowest_shop": lowest_shop,
        "by_shop": by_shop,
        "seed": seed,
    }
