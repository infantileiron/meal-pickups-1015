from copy import deepcopy
from unittest import TestCase

from app.domain.contracts import DEMOS, OTHER_POLICY, POLICY, QUERY, RECORDS
from app.domain.engine import evaluate
from app.domain.workflow import apply


def merge(result):
    catalog = {row["id"]: row for row in RECORDS}
    catalog.update({row["id"]: row for row in result["changes"]})
    return list(catalog.values())


class PickupTests(TestCase):
    def test_demos(self):
        for query, expected in DEMOS:
            items = evaluate(query, RECORDS, POLICY, {})["items"]
            self.assertEqual(items[0]["id"] if items else None, expected)

    def test_channels_and_hard_time_geo_category_constraints(self):
        result = evaluate(QUERY, RECORDS, POLICY, {})
        self.assertEqual(result["items"][0]["recall_channels"], ["category", "nearby", "time"])
        self.assertEqual([item["id"] for item in result["items"]], ["MP-01", "MP-02"])
        ended = evaluate({**QUERY, "minute": 1060}, RECORDS, POLICY, {})
        self.assertEqual([item["id"] for item in ended["items"]], ["MP-02"])

    def test_blackout_hides_live_inventory(self):
        update = apply("blackout_shop", OTHER_POLICY["blackouts"][0], RECORDS, POLICY, {})
        self.assertEqual(update["response"]["affected_tickets"], ["HN-18"])
        self.assertEqual(evaluate(QUERY, RECORDS, update["policy"], {})["items"][0]["id"], "MP-02")
        with self.assertRaises(ValueError):
            apply("reserve_pickup", {"id": "MP-01", "ticket": "ZZ-50", "quantity": 1}, RECORDS, update["policy"], {})

    def test_reservations_are_idempotent_and_reduce_capacity(self):
        request = {"id": "MP-02", "ticket": "ZZ-50", "quantity": 3}
        records = merge(apply("reserve_pickup", request, RECORDS, POLICY, {}))
        self.assertEqual(apply("reserve_pickup", request, records, POLICY, {})["response"]["status"], "already_reserved")
        self.assertEqual([row["id"] for row in evaluate(QUERY, records, POLICY, {})["items"]], ["MP-01"])

    def test_transfer_conserves_units_and_ticket(self):
        request = {"from": "MP-01", "to": "MP-02", "ticket": "HN-18", "minute": 985}
        moved = apply("transfer_pickup", request, RECORDS, OTHER_POLICY, {})
        self.assertEqual(moved["changes"][0]["bookings"], [])
        self.assertEqual(moved["changes"][1]["bookings"], [{"ticket": "HN-18", "quantity": 2}])
        self.assertEqual(RECORDS[0]["bookings"][0]["quantity"], 2)
        with self.assertRaises(ValueError):
            apply("transfer_pickup", request, merge(moved), OTHER_POLICY, {})

    def test_transfer_requires_matching_category_and_free_capacity(self):
        request = {"from": "MP-01", "to": "MP-03", "ticket": "HN-18"}
        with self.assertRaises(ValueError):
            apply("transfer_pickup", request, RECORDS, OTHER_POLICY, {})
        records = deepcopy(RECORDS)
        records[1]["capacity"] = 1
        with self.assertRaises(ValueError):
            apply("transfer_pickup", {**request, "to": "MP-02"}, records, OTHER_POLICY, {})

    def test_bad_limit_and_unknown_shop_fail(self):
        with self.assertRaises(ValueError):
            evaluate({**QUERY, "limit": True}, RECORDS, POLICY, {})
        with self.assertRaises(ValueError):
            apply("blackout_shop", {**OTHER_POLICY["blackouts"][0], "shop": "bogus"}, RECORDS, POLICY, {})
