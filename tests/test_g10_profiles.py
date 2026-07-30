import json
from pathlib import Path
import shutil
import tempfile
import unittest

from varp.g10_profiles import (
    EXPECTED_RATES,
    derive_channel_profile,
    load_and_validate,
)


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
        self.assertEqual(
            [row["timing_cycles"]["tXP"] for row in registry["profiles"]],
            [3, 4, 4, 5],
        )
        self.assertEqual(registry["derivation_table"]["row_count"], 236)

    def test_provenance_does_not_claim_official_byte_equality(self) -> None:
        provenance = load_and_validate(ROOT)["provenance"]
        self.assertEqual(
            provenance["transport_equality_to_official_bytes"],
            "not_cryptographically_established",
        )
        self.assertEqual(
            provenance["official_document_id"], "CCMTD-1725822587-3354"
        )

    def test_registry_cannot_self_declare_geometry_or_digest_changes(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            shutil.copytree(
                ROOT / "configs/dram", fixture / "configs/dram"
            )
            registry_path = fixture / "configs/dram/g10_profiles.json"
            registry = json.loads(registry_path.read_text(encoding="utf-8"))
            registry["shared"]["ranks"] = 999
            registry_path.write_text(
                json.dumps(registry, indent=2) + "\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "shared geometry"):
                load_and_validate(fixture)

            registry["shared"]["ranks"] = 2
            registry["profiles"][0]["sha256"] = "0" * 64
            registry_path.write_text(
                json.dumps(registry, indent=2) + "\n", encoding="utf-8"
            )
            with self.assertRaisesRegex(ValueError, "locked profile digest"):
                load_and_validate(fixture)

    def test_channel_profiles_change_exactly_one_registered_line(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination_root = Path(directory)
            for rate in EXPECTED_RATES:
                for channels in (1, 2, 4):
                    with self.subTest(rate=rate, channels=channels):
                        destination = (
                            destination_root / f"{rate}-{channels}.ini"
                        )
                        proof = derive_channel_profile(
                            ROOT, destination, rate, channels
                        )
                        self.assertEqual(
                            proof["normalized_sha256"],
                            proof["source_sha256"],
                        )
                        self.assertEqual(
                            destination.read_text(encoding="utf-8").count(
                                f"channels = {channels}"
                            ),
                            1,
                        )
                        self.assertEqual(
                            derive_channel_profile(
                                ROOT, destination, rate, channels
                            ),
                            proof,
                        )

    def test_channel_profile_rejects_conflicting_destination(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "profile.ini"
            destination.write_text("conflict\n", encoding="utf-8")
            with self.assertRaisesRegex(ValueError, "conflicts"):
                derive_channel_profile(ROOT, destination, 1600, 4)


if __name__ == "__main__":
    unittest.main()
