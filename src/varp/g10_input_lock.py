"""Closed validation for G10 DDR provenance and human bridge reviews."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from varp.g10_profiles import load_and_validate
from varp.workbench_support import canonical_json, strict_json_bytes


PROVENANCE_MANIFEST = Path("inputs/g10/provenance/manifest.json")
REVIEW_SCHEMA_VERSION = "varp.g10.ddr-bridge-review.v1"
EXPECTED_SELECTED_RECORD = {
    "askforcompanynda": False,
    "askforeuc": False,
    "askforlogin": True,
    "askfornda": False,
    "askforroles": False,
    "askforsla": False,
    "description": (
        "4Gb DDR3L SDRAM: MT41K1G4, MT41K512M8, MT41K256M16"
    ),
    "documentid": "CCMTD-1725822587-3354",
    "downloadUrl": (
        "/content/dam/micron/global/secure/products/data-sheet/dram/ddr3/"
        "4gb-ddr3l.pdf"
    ),
    "file_type": "pdf",
    "ispublic": True,
    "issubscribed": False,
    "last_updated": "2018-10-25",
    "subscribable": False,
    "title": "4Gb: x4, x8, x16 DDR3L SDRAM",
}
EXPECTED_REVIEW_ATTESTATIONS = {
    "manufacturer": "Micron Technology, Inc.",
    "title": "4Gb: x4, x8, x16 DDR3L SDRAM",
    "document_code": "09005aef85af8fa8",
    "revision": "Rev. R 09/18",
    "x8_family_matches_official_metadata": True,
    "date_lineage_matches_official_metadata": True,
    "cryptographic_official_pdf_equality_claimed": False,
}
REVIEW_KEYS = {
    "schema_version",
    "reviewer_identity",
    "reviewer_role",
    "decision",
    "mirror_pdf_sha256",
    "official_selected_record_sha256",
    "attestations",
}


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _closed_keys(value: dict[str, Any], expected: set[str], label: str) -> None:
    if set(value) != expected:
        raise ValueError(f"{label} keys are not closed")


def validate_provenance(root: Path) -> dict[str, Any]:
    """Validate retained transport bytes without upgrading the mirror claim."""

    manifest = strict_json_bytes((root / PROVENANCE_MANIFEST).read_bytes())
    _closed_keys(
        manifest,
        {
            "schema_version",
            "official_request",
            "mirror",
            "artifacts",
            "claims",
        },
        "G10 provenance manifest",
    )
    if manifest["schema_version"] != "varp.g10.ddr-provenance.v1":
        raise ValueError("unexpected G10 provenance schema")
    request = manifest["official_request"]
    _closed_keys(
        request,
        {"method", "url", "content_type", "body_sha256"},
        "official Micron request",
    )
    expected_body = (
        b'{"productTag":"micron:products/memory/dram-components/ddr3-sdram/'
        b'mt41k512m8da-107-p"}'
    )
    if (
        request["method"] != "POST"
        or request["content_type"] != "application/json"
        or request["url"]
        != (
            "https://www.micron.com/content/micron/us/en/products/memory/"
            "dram-components/ddr3-sdram/part-catalog/part-detail/"
            "_jcr_content.download.json/mt41k512m8da-107-p/en_US/false"
        )
        or request["body_sha256"]
        != hashlib.sha256(expected_body).hexdigest()
    ):
        raise ValueError("official Micron request identity mismatch")
    if manifest["mirror"] != {
        "transport_url": (
            "https://www.micro-processor.com/parts-file/"
            "a2-mt41k512m8da-107-p.pdf"
        )
    }:
        raise ValueError("G10 mirror transport identity mismatch")
    claims = manifest["claims"]
    if claims != {
        "mirror_equals_official_pdf_bytes": False,
        "official_metadata_identity_established": True,
        "pdf_identity_requires_two_human_bridge_reviews": True,
    }:
        raise ValueError("G10 provenance claim boundary mismatch")

    expected_artifacts = {
        "mirror_pdf",
        "official_response_headers",
        "official_response_json",
        "selected_record",
    }
    if set(manifest["artifacts"]) != expected_artifacts:
        raise ValueError("G10 provenance artifact inventory is not closed")
    for name, artifact in manifest["artifacts"].items():
        _closed_keys(
            artifact, {"path", "byte_count", "sha256"}, f"artifact {name}"
        )
        path = root / artifact["path"]
        if not path.is_file():
            raise ValueError(f"missing G10 provenance artifact: {name}")
        if path.stat().st_size != artifact["byte_count"]:
            raise ValueError(f"G10 provenance byte count mismatch: {name}")
        if _sha256(path) != artifact["sha256"]:
            raise ValueError(f"G10 provenance digest mismatch: {name}")
    if (
        manifest["artifacts"]["mirror_pdf"]["sha256"]
        != "aa71e4a25901da402147abc017818e5d52fa214c88d73f6090c229edd558be7b"
        or manifest["artifacts"]["selected_record"]["sha256"]
        != "ad9d2782e39ff7e54bc40a5285f8b8b4fc1c54d67e0d602fb4f6e96a111f5ef5"
    ):
        raise ValueError("G10 provenance locked artifact identity mismatch")

    selected_path = root / manifest["artifacts"]["selected_record"]["path"]
    selected_bytes = selected_path.read_bytes()
    selected = strict_json_bytes(selected_bytes)
    if selected != EXPECTED_SELECTED_RECORD:
        raise ValueError("selected official Micron record mismatch")
    if selected_bytes != canonical_json(selected):
        raise ValueError("selected Micron record is not canonical one-line JSON")

    response_path = root / manifest["artifacts"]["official_response_json"]["path"]
    response = strict_json_bytes(response_path.read_bytes())
    matches = [
        item
        for group in response.get("details", [])
        for item in group.get("attr", [])
        if item.get("documentid") == EXPECTED_SELECTED_RECORD["documentid"]
    ]
    if len(matches) != 1:
        raise ValueError("official response has ambiguous selected record")
    if {key: matches[0][key] for key in EXPECTED_SELECTED_RECORD} != selected:
        raise ValueError("selected record is not derived from official response")

    load_and_validate(root)
    return manifest


def validate_bridge_reviews(
    root: Path,
    review_paths: tuple[Path, Path],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Require two distinct, closed, accepted human review records."""

    if len(set(review_paths)) != 2:
        raise ValueError("two distinct bridge-review paths are required")
    manifest = validate_provenance(root)
    pdf_sha = manifest["artifacts"]["mirror_pdf"]["sha256"]
    selected_sha = manifest["artifacts"]["selected_record"]["sha256"]
    reviews: list[dict[str, Any]] = []
    identities: set[str] = set()
    for relative in review_paths:
        candidate = relative if relative.is_absolute() else root / relative
        try:
            candidate.resolve().relative_to(root.resolve())
        except ValueError as error:
            raise ValueError("G10 DDR bridge review escapes project root") from error
        review = strict_json_bytes(candidate.read_bytes())
        _closed_keys(review, REVIEW_KEYS, "G10 DDR bridge review")
        if review["schema_version"] != REVIEW_SCHEMA_VERSION:
            raise ValueError("unexpected G10 DDR bridge-review schema")
        if review["decision"] != "accepted":
            raise ValueError("G10 DDR bridge review is not accepted")
        if not review["reviewer_identity"].strip():
            raise ValueError("G10 DDR bridge reviewer identity is empty")
        if review["reviewer_role"] != "human_provenance_reviewer":
            raise ValueError("G10 DDR bridge review is not a human review")
        if (
            review["mirror_pdf_sha256"] != pdf_sha
            or review["official_selected_record_sha256"] != selected_sha
        ):
            raise ValueError("G10 DDR bridge review binds the wrong inputs")
        if review["attestations"] != EXPECTED_REVIEW_ATTESTATIONS:
            raise ValueError("G10 DDR bridge attestations are incomplete")
        identities.add(review["reviewer_identity"])
        reviews.append(review)
    if len(identities) != 2:
        raise ValueError("G10 DDR bridge reviewers are not independent")
    return reviews[0], reviews[1]
