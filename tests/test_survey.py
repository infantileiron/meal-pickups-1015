from tests.support import CatalogCase, VIEWER


class SurveyTests(CatalogCase):
    def test_survey_reports_generation_and_shop_counts(self):
        generation = self.seed()
        result = self.catalog.survey(VIEWER, {"sample_size": 4, "seed": 7})
        self.assertEqual(result["generation"], generation)
        self.assertEqual(result["sample_size"], 4)
        self.assertEqual(sum(row["sampled"] for row in result["by_shop"].values()), 4)
        self.assertLessEqual(result["available"], 4)

    def test_survey_bounds_and_seed(self):
        self.seed()
        self.assertEqual(self.catalog.survey(VIEWER, {"sample_size": 200, "seed": 3})["seed"], 3)
        with self.assertRaises(Exception):
            self.catalog.survey(VIEWER, {"sample_size": 0, "seed": 0})
        with self.assertRaises(Exception):
            self.catalog.survey(VIEWER, {"sample_size": 200, "seed": -1})
