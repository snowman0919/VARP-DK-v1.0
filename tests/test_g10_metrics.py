from __future__ import annotations

from pathlib import Path
import unittest

from varp.g10_metrics import (
    canonical_ratio,
    load_and_validate,
    nearest_rank,
    validate_row,
)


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

    def test_metric_rows_are_closed_and_arithmetically_exact(self) -> None:
        row = {
            "schema_version": "varp.g10.metric-row.v1",
            "execution_case_id": "1" * 64,
            "original_case_id": "2" * 64,
            "repetition": 0,
            "seed": 7,
            "metric_name": "max_channel_fraction",
            "scope": "run",
            "scope_id": None,
            "traffic_class": None,
            "value_kind": "ratio",
            "integer_value": None,
            "numerator": 1,
            "denominator": 4,
            "decimal": "0.25",
            "unit": "ratio",
            "evidence_type": "cosim_derived",
            "valid": True,
            "reason": None,
        }
        validate_row(ROOT, row)
        row["decimal"] = "0.250"
        with self.assertRaisesRegex(ValueError, "ratio"):
            validate_row(ROOT, row)
        row["decimal"] = "0.25"
        row["numerator"] = 1.0
        with self.assertRaisesRegex(ValueError, "requires"):
            validate_row(ROOT, row)

    def test_metric_rows_bind_metric_specific_value_kinds(self) -> None:
        row = {
            "schema_version": "varp.g10.metric-row.v1",
            "execution_case_id": "1" * 64,
            "original_case_id": "2" * 64,
            "repetition": 0,
            "seed": 7,
            "metric_name": "max_channel_fraction",
            "scope": "run",
            "scope_id": None,
            "traffic_class": None,
            "value_kind": "ratio",
            "integer_value": None,
            "numerator": 1,
            "denominator": 4,
            "decimal": "0.25",
            "unit": "ratio",
            "evidence_type": "cosim_derived",
            "valid": True,
            "reason": None,
        }
        invalid_integer_ratio = {
            **row,
            "value_kind": "integer",
            "integer_value": 1,
            "numerator": None,
            "denominator": None,
            "decimal": None,
        }
        with self.assertRaisesRegex(ValueError, "requires ratio"):
            validate_row(ROOT, invalid_integer_ratio)

        invalid_count_ratio = {
            **row,
            "metric_name": "requests_accepted",
            "value_kind": "ratio",
            "numerator": 1,
            "denominator": 1,
            "decimal": "1",
            "unit": "requests",
            "evidence_type": "rtl_simulated",
        }
        with self.assertRaisesRegex(ValueError, "requires integer"):
            validate_row(ROOT, invalid_count_ratio)

        invalid_peak_ratio = {
            **invalid_count_ratio,
            "metric_name": "prefetch_buffer_peak_tiles",
            "numerator": 100,
            "unit": "tiles",
        }
        with self.assertRaisesRegex(ValueError, "requires integer"):
            validate_row(ROOT, invalid_peak_ratio)

    def test_metric_rows_allow_only_exact_inapplicable_nulls(self) -> None:
        base = {
            "schema_version": "varp.g10.metric-row.v1",
            "execution_case_id": "1" * 64,
            "original_case_id": "2" * 64,
            "repetition": 0,
            "seed": 7,
            "metric_name": "requests_accepted",
            "scope": "run",
            "scope_id": None,
            "traffic_class": None,
            "value_kind": "null",
            "integer_value": None,
            "numerator": None,
            "denominator": None,
            "decimal": None,
            "unit": "requests",
            "evidence_type": "rtl_simulated",
            "valid": False,
            "reason": "arbitrary",
        }
        with self.assertRaisesRegex(ValueError, "not applicable"):
            validate_row(ROOT, base)

        link_null = {
            **base,
            "metric_name": "link_wire_busy_ratio",
            "unit": "ratio",
            "reason": "link_inapplicable",
        }
        validate_row(ROOT, link_null)

        prefetch_null = {
            **base,
            "metric_name": "prefetch_buffer_peak_tiles",
            "unit": "tiles",
            "reason": "prefetch_inapplicable",
        }
        validate_row(ROOT, prefetch_null)
        with self.assertRaisesRegex(ValueError, "not applicable"):
            validate_row(
                ROOT, {**prefetch_null, "reason": "link_inapplicable"}
            )


if __name__ == "__main__":
    unittest.main()
