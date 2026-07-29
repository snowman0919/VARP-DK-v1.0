from __future__ import annotations

import unittest

from varp.g01 import DEFAULT_RUN_ID, STAGES


class G01UnitTest(unittest.TestCase):
    def test_stage_contract_is_ordered(self) -> None:
        self.assertEqual(
            STAGES,
            (
                "bootstrap",
                "doctor_strict",
                "gui_doctor",
                "smoke",
                "dramsim3_build",
            ),
        )

    def test_default_run_id_is_stable(self) -> None:
        self.assertEqual(DEFAULT_RUN_ID, "g01-bootstrap")
