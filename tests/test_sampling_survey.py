import random
import threading
import time
import unittest

from app import releases, sampling, survey
from app.errors import Conflict
from app.inventory import ingest
from app.policies import stage
from app.sampling import Frame, Window, proportional_allocation
from tests.support import CatalogCase, PUBLISHER, VIEWER

SHOPS = ["bakery-a", "bakery-b", "bakery-c", "bakery-d", "bakery-e"]
# 最大门店窗口数是最小门店的 5 倍。
SHOP_SIZES = {"bakery-a": 2000, "bakery-b": 4000, "bakery-c": 6000,
              "bakery-d": 8000, "bakery-e": 10000}
# 各店真实可领比例，bakery-a（最小店）最低。
SHOP_AVAILABILITY = {"bakery-a": 0.20, "bakery-b": 0.45, "bakery-c": 0.60,
                     "bakery-d": 0.75, "bakery-e": 0.90}


def slot_record(identity, shop, available):
    if available:
        capacity, bookings = 2, []
    else:
        capacity, bookings = 1, [{"ticket": f"TK-{identity[-6:]}", "quantity": 1}]
    return {"id": identity, "shop": shop, "category": "bread", "x_km": 0.1, "y_km": 0.1,
            "start": 1020, "end": 1060, "capacity": capacity, "bookings": bookings}


def build_large_catalog(catalog, blackout_shop=None, expected=None):
    """3 万窗口、5 店、窗口数相差 5 倍，返回 (generation, 全量盘点比例, 每店比例)。

    expected=None 时在当前 live 版本之上再发布（用于模拟闭店/重发场景）。
    """

    survey.FRAME_CACHE.clear()
    events, per_shop = [], {}
    counter = 0
    for shop in SHOPS:
        available_count = round(SHOP_SIZES[shop] * SHOP_AVAILABILITY[shop])
        per_shop[shop] = available_count / SHOP_SIZES[shop]
        for position in range(SHOP_SIZES[shop]):
            counter += 1
            identity = f"MP-{counter:06d}"
            events.append({"id": identity, "sequence": 1,
                           "record": slot_record(identity, shop, position < available_count)})
    policy = {"category_aliases": {}, "recall_limit": 20, "blackouts": []}
    if blackout_shop:
        policy["blackouts"] = [{"shop": blackout_shop, "start": 1000, "end": 1100,
                                "reason": "停电闭店"}]
    with catalog.store.transaction(write=True) as db:
        if expected is None:
            current = releases.active(db)
            expected = current["generation"] if current else 0
        for start in range(0, len(events), 1000):
            ingest(db, events[start:start + 1000])
        revision = stage(db, policy, "perf")["revision"]
        generation = releases.publish(db, revision, expected, "perf")["generation"]
    total_available = sum(round(SHOP_SIZES[s] * SHOP_AVAILABILITY[s]) for s in SHOPS)
    census = total_available / sum(SHOP_SIZES.values())
    return generation, census, per_shop


class AllocationTests(unittest.TestCase):
    def test_proportional_to_shop_sizes_and_every_shop_sampled(self):
        allocation = proportional_allocation(SHOP_SIZES, 200)
        self.assertEqual(sum(allocation.values()), 200)
        self.assertTrue(all(allocation[shop] >= 1 for shop in SHOPS))
        # 大店按窗口数比例拿样本；最小店受每层保底约束，抽样比例天然更高。
        big = ["bakery-b", "bakery-c", "bakery-d", "bakery-e"]
        ratios = [allocation[shop] / SHOP_SIZES[shop] for shop in big]
        self.assertLess(max(ratios) / min(ratios), 1.1)
        self.assertEqual(allocation["bakery-a"], 13)  # 200 * 2000/30000 ≈ 13.3
        self.assertEqual(allocation["bakery-e"], 67)  # 200 * 10000/30000 ≈ 66.7

    def test_sample_smaller_than_shop_count(self):
        allocation = proportional_allocation(SHOP_SIZES, 2)
        self.assertEqual(sum(allocation.values()), 2)
        self.assertEqual(sum(1 for value in allocation.values() if value), 2)

    def test_sample_larger_than_population_clamps(self):
        sizes = {"a": 3, "b": 7}
        self.assertEqual(sum(proportional_allocation(sizes, 500).values()), 10)

    def test_deterministic_for_fixed_seed(self):
        windows = []
        index = 0
        for shop in SHOPS:
            for _ in range(100):
                index += 1
                windows.append(Window(f"w{index:03d}", shop, index % 3 != 0))
        frame = Frame(1, "checksum", tuple(windows))
        first = sampling.estimate(frame, 200, seed=11)
        second = sampling.estimate(frame, 200, seed=11)
        self.assertEqual(first, second)
        other = sampling.estimate(frame, 200, seed=12)
        self.assertNotEqual(other["available"], first["available"])


class WeightedEstimateTests(unittest.TestCase):
    def _frame(self):
        windows, index = [], 0
        for shop in SHOPS:
            for _ in range(SHOP_SIZES[shop] // 20):  # 缩小总体但保持 5 倍差距
                index += 1
                available = (index % 100) / 100 < SHOP_AVAILABILITY[shop]
                windows.append(Window(f"MP-{index:05d}", shop, available))
        return Frame(7, "digest", tuple(windows))

    def test_weighted_estimate_matches_census_in_expectation(self):
        frame = self._frame()
        census = sum(1 for w in frame.windows if w.available) / len(frame.windows)
        estimates = [sampling.estimate(frame, 200, seed)["share"] for seed in range(300)]
        self.assertAlmostEqual(sum(estimates) / len(estimates), census, delta=0.01)

    def test_lowest_shop_is_reported(self):
        frame = self._frame()
        result = sampling.estimate(frame, 200, seed=3)
        self.assertEqual(result["lowest_shop"], "bakery-a")
        self.assertEqual(min(result["by_shop"], key=lambda s: result["by_shop"][s]["share"]),
                         result["lowest_shop"])

    def test_weighted_estimator_beats_naive_mean_under_unequal_sampling(self):
        # 小门店保底一个样本导致抽样比例不等：简单平均有偏，按窗口数加权无偏。
        rng = random.Random(99)
        windows, index = [], 0
        for shop in SHOPS:
            for _ in range(SHOP_SIZES[shop] // 10):
                index += 1
                windows.append(Window(f"MP-{index:05d}", shop,
                                      rng.random() < SHOP_AVAILABILITY[shop]))
        frame = Frame(8, "digest", tuple(windows))
        census = sum(1 for w in frame.windows if w.available) / len(frame.windows)
        weighted_error = naive_error = 0.0
        rounds = 200
        for seed in range(rounds):
            result = sampling.estimate(frame, 200, seed=seed)
            naive = sum(row["share"] for row in result["by_shop"].values()) / len(result["by_shop"])
            weighted_error += abs(result["share"] - census)
            naive_error += abs(naive - census)
        self.assertLess(weighted_error / rounds, naive_error / rounds)

    def test_simple_random_sampling_can_miss_small_shop(self):
        # 朴素简单随机抽样：小店占总体 5%、每轮抽 20 个，落空概率 0.95^20 ≈ 35.8%。
        rng = random.Random(5)
        population = [Window(f"t{i:04d}", "small" if i < 50 else "large", True)
                      for i in range(1000)]
        trials = 1000
        misses = sum(not any(window.shop == "small" for window in rng.sample(population, 20))
                     for _ in range(trials))
        self.assertAlmostEqual(misses / trials, 0.95 ** 20, delta=0.06)
        # 同一总体走分层抽样：小店每一轮都至少有一个样本，门店口径不会缺失。
        frame = Frame(9, "d", tuple(population))
        for seed in range(50):
            result = sampling.estimate(frame, 20, seed=seed)
            self.assertGreaterEqual(result["by_shop"]["small"]["sampled"], 1)
            self.assertEqual(set(result["by_shop"]), {"small", "large"})


class SurveyIntegrationTests(CatalogCase):
    def setUp(self):
        super().setUp()
        self.generation, self.census, _ = build_large_catalog(self.catalog)

    def test_sample_size_and_shop_coverage(self):
        result = self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 7})
        self.assertEqual(result["generation"], self.generation)
        self.assertEqual(result["sample_size"], 200)
        self.assertEqual(result["population_size"], 30000)
        # 分层抽样保证五家门店每一家都抽到，最小门店不会一次也抽不到。
        self.assertEqual(set(result["by_shop"]), set(SHOPS))
        self.assertTrue(all(row["sampled"] >= 1 for row in result["by_shop"].values()))
        self.assertEqual(sum(row["sampled"] for row in result["by_shop"].values()), 200)

    def test_sixty_round_average_within_one_percentage_point(self):
        shares = [self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 100 + round_})["share"]
                  for round_ in range(60)]
        self.assertLess(abs(sum(shares) / len(shares) - self.census), 0.01)

    def test_lowest_shop_in_sample(self):
        result = self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 21})
        self.assertEqual(result["lowest_shop"], "bakery-a")

    def test_blackout_turns_whole_shop_unavailable_in_new_version(self):
        before = self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 5})
        new_generation, _, _ = build_large_catalog(self.catalog, blackout_shop="bakery-b")
        self.assertNotEqual(new_generation, self.generation)
        after = self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 5})
        self.assertEqual(after["generation"], new_generation)
        self.assertEqual(after["by_shop"]["bakery-b"]["available"], 0)
        self.assertEqual(after["by_shop"]["bakery-b"]["share"], 0.0)
        self.assertLess(after["share"], before["share"])

    def test_failed_publish_keeps_old_version_next_round_uses_new_on_success(self):
        # expected_generation=0 与当前 live 版本不符，CAS 发布必须失败且保留旧版。
        payload = {"expected_generation": 0, "revision": 1}
        with self.assertRaises(Conflict):
            self.catalog.edit(PUBLISHER, "publish", payload, "stale-publish")
        still_old = self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 9})
        self.assertEqual(still_old["generation"], self.generation)
        with self.catalog.store.transaction(write=True) as db:
            new_revision = stage(db, {"category_aliases": {}, "recall_limit": 20,
                                      "blackouts": []}, "perf")["revision"]
            next_generation = releases.publish(
                db, new_revision, self.generation, "perf")["generation"]
        immediate = self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 9})
        self.assertEqual(immediate["generation"], next_generation)

    def test_each_round_pins_one_immutable_version_under_concurrency(self):
        barrier = threading.Barrier(8)
        results, errors = [], []

        def worker():
            try:
                barrier.wait()
                for _ in range(25):
                    results.append(self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 4}))
            except Exception as exc:  # pragma: no cover - 失败时留证
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        time.sleep(0.05)
        build_large_catalog(self.catalog, blackout_shop="bakery-c")
        for thread in threads:
            thread.join()
        self.assertFalse(errors)
        generations = {row["generation"] for row in results}
        self.assertLessEqual(len(generations), 2)
        # 同一 generation 的每一轮结果必须完全一致（帧不可变、种子固定）。
        for generation in generations:
            pinned = [row for row in results if row["generation"] == generation]
            self.assertEqual({(row["share"], row["available"], row["lowest_shop"]) for row in pinned},
                             {(pinned[0]["share"], pinned[0]["available"], pinned[0]["lowest_shop"])})

    def test_performance_p95_under_80ms_at_30k_windows(self):
        self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 0})  # 预热帧缓存
        timings = []
        for round_ in range(300):
            start = time.perf_counter()
            self.catalog.survey(VIEWER, {"sample_size": 200, "seed": round_})
            timings.append((time.perf_counter() - start) * 1000)
        timings.sort()
        p95 = timings[int(0.95 * len(timings))]
        self.assertLess(p95, 80, f"p95={p95:.1f}ms")
        # 每小时 240 轮等价于每轮预算 15 秒，实测中位数应远低于该预算。
        self.assertLess(timings[len(timings) // 2], 20)
