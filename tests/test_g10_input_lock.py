from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import tempfile
import unittest

from varp.g10_input_lock import (
    EXPECTED_REVIEW_ATTESTATIONS,
    REVIEW_SCHEMA_VERSION,
    validate_bridge_reviews,
    validate_provenance,
)


ROOT = Path(__file__).resolve().parents[1]


class G10InputLockTests(unittest.TestCase):
    def _review(self, identity: str) -> dict[str, object]:
        return {
            "schema_version": REVIEW_SCHEMA_VERSION,
            "reviewer_identity": identity,
            "reviewer_role": "human_provenance_reviewer",
            "decision": "accepted",
            "mirror_pdf_sha256": (
                "aa71e4a25901da402147abc017818e5d52fa214c88d73f6090c229edd558be7b"
            ),
            "official_selected_record_sha256": (
                "ad9d2782e39ff7e54bc40a5285f8b8b4fc1c54d67e0d602fb4f6e96a111f5ef5"
            ),
            "attestations": deepcopy(EXPECTED_REVIEW_ATTESTATIONS),
        }

    def test_retained_provenance_and_profiles_are_closed(self) -> None:
        manifest = validate_provenance(ROOT)
        self.assertFalse(
            manifest["claims"]["mirror_equals_official_pdf_bytes"]
        )
        self.assertEqual(
            manifest["artifacts"]["mirror_pdf"]["byte_count"], 3184894
        )

    def test_two_distinct_human_reviews_are_mandatory(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            review_root = Path(directory)
            first = review_root / "first.json"
            second = review_root / "second.json"
            first.write_text(
                json.dumps(self._review("reviewer-a"), sort_keys=True) + "\n",
                encoding="utf-8",
            )
            second.write_text(
                json.dumps(self._review("reviewer-b"), sort_keys=True) + "\n",
                encoding="utf-8",
            )
            validate_bridge_reviews(
                ROOT,
                (first.relative_to(ROOT), second.relative_to(ROOT)),
            )

            second.write_text(
                json.dumps(self._review("reviewer-a"), sort_keys=True) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "not independent"):
                validate_bridge_reviews(
                    ROOT, (first.relative_to(ROOT), second.relative_to(ROOT))
                )

    def test_machine_or_overclaiming_review_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory(dir=ROOT) as directory:
            first = Path(directory) / "first.json"
            second = Path(directory) / "second.json"
            bad = self._review("reviewer-a")
            bad["reviewer_role"] = "automated_agent"
            first.write_text(
                json.dumps(bad, sort_keys=True) + "\n", encoding="utf-8"
            )
            second.write_text(
                json.dumps(self._review("reviewer-b"), sort_keys=True) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "not a human review"):
                validate_bridge_reviews(
                    ROOT, (first.relative_to(ROOT), second.relative_to(ROOT))
                )

    def test_manifest_cannot_self_authorize_provenance_mutations(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            fixture = Path(directory)
            shutil.copytree(ROOT / "inputs", fixture / "inputs")
            shutil.copytree(ROOT / "configs", fixture / "configs")
            manifest_path = fixture / "inputs/g10/provenance/manifest.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            manifest["official_request"]["url"] = "https://example.invalid"
            manifest_path.write_text(
                json.dumps(manifest, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(ValueError, "request identity"):
                validate_provenance(fixture)

            manifest["official_request"]["url"] = (
                "https://www.micron.com/content/micron/us/en/products/memory/"
                "dram-components/ddr3-sdram/part-catalog/part-detail/"
                "_jcr_content.download.json/mt41k512m8da-107-p/en_US/false"
            )
            pdf = fixture / "inputs/g10/provenance/4Gb_DDR3L.pdf"
            pdf.write_bytes(pdf.read_bytes() + b"forged")
            manifest["artifacts"]["mirror_pdf"]["byte_count"] = pdf.stat().st_size
            manifest["artifacts"]["mirror_pdf"]["sha256"] = hashlib.sha256(
                pdf.read_bytes()
            ).hexdigest()
            manifest["artifacts"]["extra"] = deepcopy(
                manifest["artifacts"]["selected_record"]
            )
            manifest_path.write_text(
                json.dumps(manifest, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError, "artifact inventory is not closed"
            ):
                validate_provenance(fixture)

            del manifest["artifacts"]["extra"]
            manifest_path.write_text(
                json.dumps(manifest, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            with self.assertRaisesRegex(
                ValueError, "locked artifact identity"
            ):
                validate_provenance(fixture)


if __name__ == "__main__":
    unittest.main()
