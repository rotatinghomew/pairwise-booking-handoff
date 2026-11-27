"""与 inputs/claims.json 观测逐条对齐的确认单核对。"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from idv.app import Assembly


class ClaimsObservationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(__file__).resolve().parents[1]
        self.a = Assembly(self.root / "inputs")
        self.claims = self.a.inputs["claims"]

    def test_ask_offer_matches_observed_revision_and_registration(self):
        row = self.claims["ask"]
        self.a.clock.set(row["at"])
        offer = self.a.migration.create_offer(
            row["booking"], row["recipient"], row["client"])
        self.assertEqual(offer["revision_seen"], row["revision_seen"])
        self.assertEqual(offer["relying_revision"], row["relying_revision"])
        self.assertEqual(offer["recipient"], row["recipient"])
        self.assertEqual(offer["status"], "asked")
        # 确认单只带成对主体，不带观测中的内部 subject
        self.assertNotIn(row["subject"], str(offer))

    def test_refreshed_offer_uses_restored_revision_five(self):
        row = self.claims["refreshed"]
        self.a.clock.set(11)
        offer = self.a.migration.create_offer(
            row["booking"], row["recipient"], row["client"])
        self.a.clock.set(row["at"])
        refreshed = self.a.migration.refresh_offer(offer["offer_id"])
        self.assertEqual(refreshed["relying_revision"], row["relying_revision"])
        self.assertEqual(refreshed["revision_seen"], row["revision_seen"])

    def test_blue_claim_uses_blue_sector_subject(self):
        row = self.claims["blue"]
        self.a.clock.set(row["at"])
        offer = self.a.migration.create_offer(
            row["booking"], row["recipient"], row["client"])
        expected_sub = self.a.idp.subject_for(row["subject"], "blue-only")
        # 确认单内部持有的成对主体落在 blue 扇区，且不含内部编号
        internal_offer = self.a.migration.get_offer(offer["offer_id"])
        self.assertEqual(internal_offer.sub, expected_sub)
        self.assertNotIn(row["subject"], offer["offer_id"])


if __name__ == "__main__":
    unittest.main()
