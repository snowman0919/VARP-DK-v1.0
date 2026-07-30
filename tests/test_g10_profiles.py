from pathlib import Path
import unittest

from varp.g10_profiles import EXPECTED_RATES, load_and_validate


ROOT = Path(__file__).resolve().parents[1]


class G10ProfileTests(unittest.TestCase):
    def test_matched_geometry_profiles_and_derivations(self) -> None:
        registry = load_and_validate(ROOT)
        self.assertEqual(
            tuple(row["rate_mtps"] for row in registry["profiles"]),
            EXPECTED_RATES,
        )
        self.assertEqual(
            [row["tck_ns"] for row in registry["profiles"]],
            ["2.5", "1.875", "1.5", "1.25"],
        )

    def test_provenance_does_not_claim_official_byte_equality(self) -> None:
        provenance = load_and_validate(ROOT)["provenance"]
        self.assertEqual(
            provenance["transport_equality_to_official_bytes"],
            "not_cryptographically_established",
        )
        self.assertEqual(
            provenance["official_document_id"], "CCMTD-1725822587-3354"
        )


if __name__ == "__main__":
    unittest.main()
