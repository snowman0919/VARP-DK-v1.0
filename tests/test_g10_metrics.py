from __future__ import annotations

from pathlib import Path
import unittest

from varp.g10_metrics import canonical_ratio, load_and_validate, nearest_rank


ROOT = Path(__file__).resolve().parents[1]


class G10MetricTests(unittest.TestCase):
    def test_registry_contains_exact_44_plus_12_definitions(self) -> None:
        registry = load_and_validate(ROOT)
        self.assertEqual(registry["inherited"]["count"], 44)
        self.assertEqual(registry["additions"]["count"], 12)
        self.assertEqual(registry["total_count"], 56)
        self.assertNotIn(
            "physical_measured", registry["full_child_evidence_types"]
        )

    def test_nearest_rank_is_integer_and_exact(self) -> None:
        values = list(range(1, 21))
        self.assertEqual(nearest_rank(values, 50), 10)
        self.assertEqual(nearest_rank(values, 95), 19)
        self.assertEqual(nearest_rank([7], 50), 7)
        with self.assertRaisesRegex(ValueError, "population is empty"):
            nearest_rank([], 50)
        for invalid in ([1.5, 2.5], [True, 1]):
            with self.assertRaisesRegex(ValueError, "integers"):
                nearest_rank(invalid, 50)

    def test_ratios_retain_exact_integer_operands(self) -> None:
        self.assertEqual(
            canonical_ratio(1, 8),
            {"numerator": 1, "denominator": 8, "decimal": "0.125"},
        )
        third = canonical_ratio(1, 3)
        self.assertEqual(third["numerator"], 1)
        self.assertEqual(third["denominator"], 3)
        self.assertTrue(third["decimal"].startswith("0.3333333333"))
        with self.assertRaisesRegex(ValueError, "requires"):
            canonical_ratio(1, 0)
        for numerator, denominator in ((0.5, 1), (1, 2.0), (True, 1)):
            with self.assertRaisesRegex(ValueError, "requires"):
                canonical_ratio(numerator, denominator)


if __name__ == "__main__":
    unittest.main()
