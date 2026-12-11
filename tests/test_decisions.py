"""Validate concrete source-backed decisions and case-specific degradation."""
from service.domain import decisions
from tests.test_cycle import EvidenceCase


class SharedDecisionTests(EvidenceCase):
    def test_validation_rejects_bad_fixture_document(self):
        with self.assertRaises(ValueError):
            decisions.validate(self.sample["initial"]["rows"][-1]["record"])

    def test_foreign_question_fields_are_rejected(self):
        with self.assertRaises(ValueError):
            decisions.query(self.sample["request"]["query"] | {"secret": "not-a-question"})

    def test_issued_quotes_are_exact_indexed_text(self):
        self.seed()
        result = self.find()
        originals = {entry["document"]: entry["record"] for entry in self.sample["initial"]["rows"]}
        self.assertEqual(result["decision"], self.sample["first"])
        self.assertTrue(result["citations"])
        for citation in result["citations"]:
            with self.subTest(document=citation["document"]):
                self.assertEqual(citation["quotation"], originals[citation["document"]]["quotation"])
                self.assertEqual(len(citation["reference"]), 64)
                self.assertEqual(citation["edition"], "morning-edition")

    def test_business_constraints_cannot_be_replaced_with_keywords(self):
        self.seed()
        value = self.find(words="unrelated lexical wording")
        self.assertEqual(value["decision"], self.sample["first"])
        self.action("stage", self.sample["revised"])
        self.publish(self.sample["revised"])
        current = self.find(words="unrelated lexical wording")
        self.assertEqual(current["decision"], self.sample["second"])

    def test_first_query_and_follow_up_differ_after_refinement(self):
        self.seed()
        request = self.sample["request"]
        result = self.call("compare-evidence-questions", request | {"against": request["query"] | self.sample["changes"]})
        self.assertNotEqual(result["first"], result["second"])


class NurseryProvenanceTests(EvidenceCase):
    def test_cycle_appears_on_computed_ancestry(self):
        self.seed()
        row = self.sample["initial"]["rows"][2]
        details = row["record"]["details"] | {"scion_parent": "graft-07"}
        self.patch("loop-in-ledger", [row | {"record": row["record"] | {"details": details}}])
        report = self.find()["decision"]["diagnostic"]
        self.assertEqual(report["observed"]["lineage_problems"], ["cyclic-scion-lineage"])
        self.assertEqual(report["failed"], ["scion_lineage"])

    def test_bystander_plant_does_not_join_ancestry(self):
        self.seed()
        row = self.sample["initial"]["rows"][2]
        data = row["record"]["details"] | {"unit": "graft-08", "rootstock": "unlisted-root"}
        self.amend("bystander-record", {"details": data}, source_index=2, outer={"scope": "closed"})
        result = self.find()
        self.assertEqual(result["decision"], self.sample["first"])
        self.assertNotIn("bystander-record", {ref["document"] for ref in result["citations"]})

    def test_same_consent_intake_for_other_recipient_does_not_supply_quote(self):
        self.seed()
        row = self.sample["initial"]["rows"][4]
        self.amend("other-recipient", {"details": row["record"]["details"] | {"recipient": "different-nursery"}}, source_index=4)
        decision = self.find(recipient="third-nursery")
        self.assertEqual(decision["decision"]["diagnostic"]["failed"], ["receiving_consent"])
        self.assertNotIn("other-recipient", [item["document"] for item in decision["citations"]])

    def test_consent_excludes_final_day_and_unlisted_site(self):
        self.seed()
        self.assertTrue(self.find(day=91)["decision"]["issuable"])
        self.assertFalse(self.find(day=92)["decision"]["issuable"])
        self.assertFalse(self.find(site="west-greenhouse")["decision"]["issuable"])
