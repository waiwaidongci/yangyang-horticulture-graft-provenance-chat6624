"""Regression tests for the 停办晨报 (suspension morning report) feature.

Every paragraph of the operational brief is exercised here:

* title-only consent edits record zero suspended households while a
  reassignment counts only the household that loses eligibility;
* sealing is immutable and post-seal corrections defer to the next review;
* inclusive disjoint bin partitions with negotiated widths and the joint
  two-state privacy invariant for overlapping rosters;
* trial negotiation (turn-taking, narrowest achievable width), counter
  priority and Pareto adoption;
* the canonical 甲乙丙 / 乙丙丁 four-household example and the 20-run /
  150 ms trial budget;
* afternoon supplementation, report-number snapshots, concurrent clerks and
  retry idempotency;
* HTTP and CLI entry points.
"""
from concurrent.futures import ThreadPoolExecutor
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from service.application import Application
from service.domain import morning as morning_domain
from service.domain import morning_bins as mb
from service.domain.workflow import ACTIONS, configure
from service.http_api import ApiServer
from service.scenario import load_steps, play

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / "fixtures" / "morning_report.json"

JIA, YI, BING, DING = "jia", "yi", "bing", "ding"
FOUR = [JIA, YI, BING, DING]
MUTUAL = [JIA, YI, BING]          # 互助组 甲乙丙
RECEPTION = [YI, BING, DING]       # 接苗班 乙丙丁
LEAK_TRUTH = {JIA: mb.SUSPENDED, YI: mb.SUSPENDED,
              BING: mb.ACTIVE, DING: mb.ACTIVE}

MUTUAL_GROUP = {"group_id": "mutual-aid", "label": "互助组",
                "members": MUTUAL, "max_width": 1}
RECEPTION_GROUP = {"group_id": "reception-shift", "label": "接苗班",
                   "members": RECEPTION, "max_width": 1}


class MorningCase(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db_path = Path(self.directory.name) / "morning.sqlite3"
        self.app = Application(self.db_path, configure, ACTIONS,
                               set(ACTIONS) & {
                                   "seal-morning-review", "publish-morning-report",
                                   "supplement-morning-report",
                                   "register-morning-batch"})

    def call(self, action, data, request_id=None):
        return self.app.dispatch(action, data, request_id)[0]

    def seed_title_batch(self, batch_no="B-TITLE"):
        slips = [
            {"household": h, "slip_id": f"Q-{h}", "original": "eligible",
             "consent": {"doc": "C-1", "title": "同意书旧标题", "assignee": h}}
            for h in FOUR]
        self.call("register-morning-batch", {"batch_no": batch_no, "actor": "teller-1",
                                             "slips": slips})
        review = [{"household": h, "conclusion": "eligible",
                   "consent": {"doc": "C-1", "title": "今天只改了标题", "assignee": h}}
                  for h in FOUR]
        return self.call("seal-morning-review",
                         {"batch_no": batch_no, "actor": "teller-1", "review": review})

    def seed_privacy_batch(self, batch_no="B-PRIV", truth=None):
        truth = truth or LEAK_TRUTH
        slips = [{"household": h, "slip_id": f"Q-P-{h}", "original": "eligible"}
                 for h in FOUR]
        self.call("register-morning-batch", {"batch_no": batch_no, "actor": "counter-1",
                                             "slips": slips})
        review = [{"household": h, "conclusion": truth[h]} for h in FOUR]
        return self.call("seal-morning-review",
                         {"batch_no": batch_no, "actor": "counter-1", "review": review})

    def publish_canonical(self, protect="mutual-aid", batch="B-PRIV"):
        self.seed_privacy_batch(batch)
        return self.call("publish-morning-report", {
            "batch_no": batch, "actor": "counter-1", "protect": protect,
            "groups": [MUTUAL_GROUP, RECEPTION_GROUP]})


class SealingStoryTests(MorningCase):
    def test_title_only_consent_change_counts_zero_households(self):
        sealed = self.seed_title_batch()
        self.assertEqual(sealed["suspended_count"], 0)
        self.assertEqual(sealed["lost_households"], [])
        self.assertEqual(set(sealed["title_only_changes"]), set(FOUR))
        for row in sealed["households"]:
            self.assertEqual(row["original"], mb.ACTIVE)
            self.assertEqual(row["today"], mb.ACTIVE)
            self.assertTrue(row["document_changed"])
            self.assertFalse(row["conclusion_changed"])
            self.assertEqual(row["change_kind"], morning_domain.TITLE_ONLY)
        readback = self.call("read-morning-batch", {"batch_no": "B-TITLE"})
        self.assertEqual(readback["suspended_count"], 0)
        self.assertEqual({h["household"]: (h["original"], h["today"])
                          for h in readback["households"]},
                         {h: (mb.ACTIVE, mb.ACTIVE) for h in FOUR})

    def test_reassignment_counts_only_the_household_that_loses_eligibility(self):
        slips = [
            {"household": JIA, "slip_id": "Q-R1", "original": "eligible",
             "consent": {"doc": "C-9", "title": "同意书", "assignee": JIA}},
            {"household": YI, "slip_id": "Q-R2", "original": "eligible",
             "consent": {"doc": "C-10", "title": "同意书", "assignee": YI}},
        ]
        self.call("register-morning-batch", {"batch_no": "B-RE", "slips": slips})
        sealed = self.call("seal-morning-review", {
            "batch_no": "B-RE",
            "review": [
                {"household": JIA, "conclusion": "suspended", "change": "reassignment",
                 "consent": {"doc": "C-9", "assignee": "wu"}},
                {"household": YI, "conclusion": "eligible",
                 "consent": {"doc": "C-10", "assignee": YI}},
            ]})
        self.assertEqual(sealed["suspended_count"], 1)
        self.assertEqual(sealed["lost_households"], [JIA])
        self.assertEqual(sealed["reassignments"], [JIA])

    def test_reassignment_derived_from_consent_diff_without_explicit_conclusion(self):
        slips = [{"household": JIA, "slip_id": "Q-X1", "original": "eligible",
                  "consent": {"doc": "C-9", "assignee": JIA}}]
        self.call("register-morning-batch", {"batch_no": "B-DERIVE", "slips": slips})
        sealed = self.call("seal-morning-review", {
            "batch_no": "B-DERIVE",
            "review": [{"household": JIA,
                        "consent": {"doc": "C-9", "assignee": "someone-else"}}]})
        self.assertEqual(sealed["households"][0]["today"], mb.SUSPENDED)
        self.assertEqual(sealed["suspended_count"], 1)

    def test_late_correction_does_not_change_sealed_result(self):
        self.seed_title_batch()
        correction = self.call("record-morning-correction", {
            "batch_no": "B-TITLE", "household": JIA,
            "correction": {"title": "迟到的订正"}})
        self.assertEqual(correction["disposition"], "deferred_next_review")
        self.assertFalse(correction["sealed_result_changed"])
        readback = self.call("read-morning-batch", {"batch_no": "B-TITLE"})
        self.assertEqual(readback["suspended_count"], 0)
        self.assertEqual(len(readback["deferred_corrections"]), 1)
        self.assertEqual(readback["deferred_corrections"][0]["correction"]["title"],
                         "迟到的订正")

    def test_sealed_batch_rejects_different_review_and_replays_same(self):
        review = [{"household": h, "conclusion": "eligible"} for h in FOUR]
        self.call("register-morning-batch", {"batch_no": "B-LOCK",
                                             "slips": [{"household": h,
                                                        "original": "eligible"} for h in FOUR]})
        first = self.call("seal-morning-review",
                          {"batch_no": "B-LOCK", "review": review})
        retry = self.call("seal-morning-review",
                          {"batch_no": "B-LOCK", "review": review})
        self.assertTrue(retry["already_sealed"])
        self.assertEqual(retry["suspended_count"], first["suspended_count"])
        with self.assertRaises(Exception) as caught:
            self.call("seal-morning-review", {"batch_no": "B-LOCK",
                                              "review": [{"household": h,
                                                          "conclusion": "suspended"}
                                                         for h in FOUR]})
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "morning_batch_sealed")

    def test_sealed_state_survives_application_restart(self):
        self.seed_privacy_batch()
        self.app = Application(self.db_path, configure, ACTIONS,
                               set(ACTIONS) & {"seal-morning-review"})
        readback = self.call("read-morning-batch", {"batch_no": "B-PRIV"})
        self.assertEqual(readback["suspended_count"], 2)
        self.assertEqual([h["today"] for h in readback["households"]],
                         [mb.SUSPENDED, mb.SUSPENDED, mb.ACTIVE, mb.ACTIVE])


class PartitionEngineTests(unittest.TestCase):
    def test_every_count_partition_covers_zero_to_size_inclusive_disjoint(self):
        for size in range(0, 8):
            for bins in mb.iter_partitions(size):
                canonical = mb.canonical_bins(size, bins)
                self.assertEqual(canonical, bins)
                covered = []
                for bin_ in canonical:
                    self.assertEqual(bin_["hi"] - bin_["lo"],
                                     mb.partition_max_width([bin_]) if len(canonical) == 1
                                     else bin_["hi"] - bin_["lo"])
                    covered.extend(range(bin_["lo"], bin_["hi"] + 1))
                self.assertEqual(covered, list(range(size + 1)))
                self.assertEqual(mb.cell_for_count(canonical, size)[1], canonical[-1])
                self.assertEqual(mb.cell_for_count(canonical, 0)[1], canonical[0])

    def test_width_is_endpoint_difference(self):
        bins = mb.canonical_bins(3, [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}])
        self.assertEqual(mb.partition_max_width(bins), 1)
        self.assertEqual(mb.bin_widths(bins), [1, 1])
        single = mb.canonical_bins(3, [{"lo": 0, "hi": 3}])
        self.assertEqual(mb.partition_max_width(single), 3)
        exact = mb.canonical_bins(3, [{"lo": i, "hi": i} for i in range(4)])
        self.assertEqual(mb.partition_max_width(exact), 0)

    def test_canonical_naive_binary_pair_leaks_jia_and_ding(self):
        check = mb.check_transcript(
            FOUR, [(MUTUAL, 2, 3), (RECEPTION, 0, 1)])
        self.assertFalse(check["private"])
        self.assertEqual(set(check["leaks"]), {JIA, DING})
        self.assertFalse(check["households"][JIA]["active"])
        self.assertFalse(check["households"][DING]["suspended"])

    def test_canonical_universal_safe_schemes_are_the_three_known_ones(self):
        groups = [{"group_id": "M", "members": MUTUAL},
                  {"group_id": "R", "members": RECEPTION}]
        safe, order, asks, rosters = mb.search_schemes(
            FOUR, groups, privacy=mb.PRIVACY_SCHEME, pool_caps=False)
        vectors = sorted({(s["widths"]["M"], s["widths"]["R"]) for s in safe})
        self.assertEqual(vectors, [(1, 3), (3, 1), (3, 3)])

    def test_trial_turn_with_mutual_cap_one_answers_reception_narrowest_three(self):
        answer = mb.narrowest_width(
            FOUR, [MUTUAL_GROUP, RECEPTION_GROUP], "reception-shift",
            truth=LEAK_TRUTH, privacy=mb.PRIVACY_SCHEME)
        self.assertTrue(answer["achievable"])
        self.assertEqual(answer["narrowest_width"], 3)
        self.assertEqual(answer["partition"], [{"lo": 0, "hi": 3}])
        self.assertEqual(answer["companion_widths"],
                         {"mutual-aid": 1, "reception-shift": 3})

    def test_counter_priority_resolves_conflict_and_reports_excess(self):
        plan = mb.resolve_plan(FOUR, [MUTUAL_GROUP, RECEPTION_GROUP],
                               truth=LEAK_TRUTH, privacy=mb.PRIVACY_SCHEME,
                               protect="mutual-aid")
        self.assertTrue(plan["conflict"])
        self.assertEqual(plan["selection"], "counter_priority")
        self.assertEqual(plan["width_report"]["mutual-aid"],
                         {"requested_width": 1, "widest_width": 1,
                          "excess_households": 0,
                          "bins": [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}]})
        self.assertEqual(plan["width_report"]["reception-shift"]["widest_width"], 3)
        self.assertEqual(plan["width_report"]["reception-shift"]["excess_households"], 2)
        selected = plan["selected"]
        self.assertEqual(selected["posted"]["mutual-aid"]["range"], [2, 3])
        self.assertEqual(selected["posted"]["reception-shift"]["range"], [0, 3])
        self.assertTrue(selected["privacy"]["private"])
        # The adopted scheme must be Pareto-optimal on excess.
        frontier_excess = {(s["excess"]["mutual-aid"], s["excess"]["reception-shift"])
                           for s in plan["frontier"]}
        chosen = (selected["excess"]["mutual-aid"],
                  selected["excess"]["reception-shift"])
        self.assertIn(chosen, frontier_excess)
        for candidate in plan["frontier"]:
            ce = (candidate["excess"]["mutual-aid"],
                  candidate["excess"]["reception-shift"])
            if ce != chosen:
                self.assertFalse(
                    ce[0] <= chosen[0] and ce[1] <= chosen[1]
                    and (ce[0] < chosen[0] or ce[1] < chosen[1]))

    def test_both_caps_satisfied_uses_requested_precision(self):
        groups = [{"group_id": "M", "members": MUTUAL, "max_width": 3},
                  {"group_id": "R", "members": RECEPTION, "max_width": 1}]
        plan = mb.resolve_plan(FOUR, groups, truth=LEAK_TRUTH,
                               privacy=mb.PRIVACY_SCHEME)
        self.assertFalse(plan["conflict"])
        self.assertEqual(plan["selection"], "within_requested_widths")
        self.assertEqual(plan["selected"]["widths"], {"M": 3, "R": 1})

    def test_explicit_unsafe_partition_is_rejected(self):
        groups = [
            {"group_id": "M", "members": MUTUAL,
             "bins": [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}]},
            {"group_id": "R", "members": RECEPTION,
             "bins": [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}]}]
        plan = mb.resolve_plan(FOUR, groups, truth=LEAK_TRUTH,
                               privacy=mb.PRIVACY_TRANSCRIPT)
        self.assertFalse(plan["feasible"])
        self.assertIsNone(plan["selected"])

    def test_pareto_front_discards_dominated_scheme(self):
        schemes = [
            {"widths": {"a": 1, "b": 3}, "excess": {"a": 0, "b": 2}},
            {"widths": {"a": 3, "b": 1}, "excess": {"a": 2, "b": 0}},
            {"widths": {"a": 3, "b": 3}, "excess": {"a": 2, "b": 2}},
        ]
        front = mb.pareto_front(schemes, "excess")
        self.assertEqual({tuple(s["excess"].values()) for s in front},
                         {(0, 2), (2, 0)})


class MorningPublicationTests(MorningCase):
    def test_morning_publication_posts_safe_bins_and_report_numbers(self):
        view = self.publish_canonical()
        self.assertEqual(view["report_count"], 2)
        self.assertEqual(view["created_reports"], ["MR-B-PRIV-01", "MR-B-PRIV-02"])
        by_group = {r["group_id"]: r for r in view["reports"]}
        self.assertEqual(by_group["mutual-aid"]["posted_range"],
                         {"lo": 2, "hi": 3, "width": 1})
        self.assertEqual(by_group["reception-shift"]["posted_range"],
                         {"lo": 0, "hi": 3, "width": 3})
        self.assertTrue(view["privacy_check"]["private"])
        self.assertEqual(view["privacy_check"]["leaks"], [])
        # Every household still has both explanations in the posted transcript.
        for household in FOUR:
            self.assertTrue(view["privacy_check"]["households"][household]["active"])
            self.assertTrue(view["privacy_check"]["households"][household]["suspended"])

    def test_report_number_returns_roster_partition_and_range_snapshot(self):
        view = self.publish_canonical()
        report_no = view["reports"][0]["report_no"]
        looked = self.call("read-morning-report", {"report_no": report_no})
        self.assertEqual(looked["report_no"], report_no)
        self.assertEqual(looked["roster"], MUTUAL)
        self.assertEqual(looked["partition"],
                         [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}])
        self.assertEqual(looked["posted_range"], {"lo": 2, "hi": 3, "width": 1})
        self.assertEqual(looked["phase"], "morning")
        # The public snapshot must not carry the sealed exact group count or
        # the exact counts inside the stored Pareto frontier.
        serialized = json.dumps(looked, ensure_ascii=False)
        self.assertNotIn("true_count", serialized)
        self.assertNotIn('"posted"', serialized)
        for scheme in looked["plan"]["frontier"]:
            self.assertEqual(set(scheme),
                             {"signature", "partitions", "widths", "excess",
                              "universal_ok"})

    def test_unknown_report_number_is_404(self):
        with self.assertRaises(Exception) as caught:
            self.call("read-morning-report", {"report_no": "MR-NOPE-99"})
        self.assertEqual(caught.exception.status, 404)
        self.assertEqual(caught.exception.code, "morning_report_unknown")

    def test_publish_before_seal_is_conflict(self):
        self.call("register-morning-batch", {"batch_no": "B-OPEN",
                                            "slips": [{"household": h} for h in FOUR]})
        with self.assertRaises(Exception) as caught:
            self.call("publish-morning-report", {"batch_no": "B-OPEN",
                                                 "groups": [MUTUAL_GROUP]})
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "morning_batch_not_sealed")

    def test_unsafe_explicit_partition_is_rejected_and_nothing_posted(self):
        self.seed_privacy_batch("B-LEAK")
        with self.assertRaises(Exception) as caught:
            self.call("publish-morning-report", {
                "batch_no": "B-LEAK",
                "groups": [
                    {"group_id": "mutual-aid", "members": MUTUAL,
                     "bins": [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}]},
                    {"group_id": "reception-shift", "members": RECEPTION,
                     "bins": [{"lo": 0, "hi": 1}, {"lo": 2, "hi": 3}]}]})
        self.assertEqual(caught.exception.status, 409)
        self.assertEqual(caught.exception.code, "no_suitable_partition")
        listed = self.call("list-morning-reports", {"batch_no": "B-LEAK"})
        self.assertEqual(listed["report_count"], 0)

    def test_retry_with_idempotency_key_posts_once(self):
        payload = {"batch_no": "B-PRIV", "protect": "mutual-aid",
                   "groups": [MUTUAL_GROUP, RECEPTION_GROUP]}
        self.seed_privacy_batch()
        first, replayed_first = self.app.dispatch(
            "publish-morning-report", payload, "morning-key-1")
        second, replayed_second = self.app.dispatch(
            "publish-morning-report", payload, "morning-key-1")
        self.assertFalse(replayed_first)
        self.assertTrue(replayed_second)
        self.assertEqual(first["report_count"], 2)
        self.assertEqual(second["report_count"], 2)
        self.assertEqual(self.call("list-morning-reports", {"batch_no": "B-PRIV"})
                         ["report_count"], 2)

    def test_natural_retry_without_key_does_not_duplicate(self):
        self.publish_canonical()
        retry = self.call("publish-morning-report", {
            "batch_no": "B-PRIV", "protect": "mutual-aid",
            "groups": [MUTUAL_GROUP, RECEPTION_GROUP]})
        self.assertEqual(retry["already_posted_groups"],
                         ["mutual-aid", "reception-shift"])
        self.assertEqual(retry["report_count"], 2)


class SupplementAndConcurrencyTests(MorningCase):
    def seed_morning(self):
        self.publish_canonical()

    def test_afternoon_supplement_plans_against_visible_transcript(self):
        self.seed_morning()
        supplement = self.call("supplement-morning-report", {
            "batch_no": "B-PRIV", "actor": "afternoon-clerk",
            "groups": [{"group_id": "jia-bing-pair", "label": "甲丙小片",
                        "members": [JIA, BING], "max_width": 1}]})
        self.assertEqual(supplement["report_count"], 3)
        self.assertEqual(supplement["created_reports"], ["MR-B-PRIV-03"])
        report = self.call("read-morning-report", {"report_no": "MR-B-PRIV-03"})
        self.assertEqual(report["phase"], "supplement")
        self.assertEqual(report["roster"], [JIA, BING])
        self.assertEqual(report["posted_range"], {"lo": 1, "hi": 2, "width": 1})
        self.assertTrue(supplement["privacy_check"]["private"])

    def test_supplement_accepts_two_groups_and_rejects_three(self):
        self.seed_morning()
        ok = self.call("supplement-morning-report", {
            "batch_no": "B-PRIV",
            "groups": [{"group_id": "g-one", "members": [DING]},
                       {"group_id": "g-two", "members": [BING, DING]}]})
        self.assertEqual(ok["report_count"], 4)
        with self.assertRaises(Exception) as caught:
            self.call("supplement-morning-report", {
                "batch_no": "B-PRIV",
                "groups": [{"group_id": "g3", "members": [JIA]},
                           {"group_id": "g4", "members": [YI]},
                           {"group_id": "g5", "members": [BING]}]})
        self.assertEqual(caught.exception.status, 422)
        self.assertEqual(caught.exception.code, "too_many_groups")

    def test_old_report_number_survives_later_archive_changes(self):
        self.seed_morning()
        old_no = "MR-B-PRIV-01"
        before = self.call("read-morning-report", {"report_no": old_no})
        # Afternoon supplement, a late correction and a brand-new batch all
        # represent the midday archive changing; the old 报号 snapshot is intact.
        self.call("supplement-morning-report", {
            "batch_no": "B-PRIV",
            "groups": [{"group_id": "extra", "members": [JIA, DING], "max_width": 2}]})
        self.call("record-morning-correction",
                  {"batch_no": "B-PRIV", "household": YI, "correction": {"x": 1}})
        self.seed_title_batch("B-NEW-DAY")
        after = self.call("read-morning-report", {"report_no": old_no})
        self.assertEqual(after["roster"], before["roster"])
        self.assertEqual(after["partition"], before["partition"])
        self.assertEqual(after["posted_range"], before["posted_range"])
        self.assertEqual(after["batch_no"], "B-PRIV")

    def test_two_clerks_concurrent_distinct_supplements_both_visible(self):
        self.seed_morning()
        barrier = threading.Barrier(2)

        def supplement(group):
            barrier.wait()
            return self.app.dispatch("supplement-morning-report", {
                "batch_no": "B-PRIV",
                "groups": [group]})[0]

        groups = [
            {"group_id": "clerk-a-group", "members": [JIA, BING], "max_width": 1},
            {"group_id": "clerk-b-group", "members": [BING, DING], "max_width": 1},
        ]
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(supplement, groups))
        self.assertEqual(len(results), 2)
        listing = self.call("list-morning-reports", {"batch_no": "B-PRIV"})
        self.assertEqual(listing["report_count"], 4)
        self.assertEqual({r["group_id"] for r in listing["reports"]},
                         {"mutual-aid", "reception-shift",
                          "clerk-a-group", "clerk-b-group"})
        privacy = self.call("verify-morning-privacy", {"batch_no": "B-PRIV"})
        self.assertTrue(privacy["private"], privacy)
        # Unique constraint (batch, group) means no duplicate张贴.
        with self.app.storage.connection() as db:
            rows = db.execute(
                "SELECT group_id, COUNT(*) c FROM morning_reports "
                "WHERE batch_no='B-PRIV' GROUP BY group_id").fetchall()
        self.assertTrue(all(row["c"] == 1 for row in rows))

    def test_two_clerks_concurrent_same_supplement_posts_once(self):
        self.seed_morning()
        barrier = threading.Barrier(2)
        payload = {"batch_no": "B-PRIV",
                   "groups": [{"group_id": "same-afternoon-group",
                               "members": [JIA, DING], "max_width": 2}]}

        def run(_):
            barrier.wait()
            return self.app.dispatch("supplement-morning-report", payload)[0]

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(run, range(2)))
        self.assertEqual({r["report_count"] for r in results}, {3})
        listing = self.call("list-morning-reports", {"batch_no": "B-PRIV"})
        self.assertEqual(len([r for r in listing["reports"]
                              if r["group_id"] == "same-afternoon-group"]), 1)

    def test_concurrent_same_idempotency_key_applies_once(self):
        self.seed_privacy_batch()
        payload = {"batch_no": "B-PRIV", "protect": "mutual-aid",
                   "groups": [MUTUAL_GROUP, RECEPTION_GROUP]}
        with ThreadPoolExecutor(max_workers=6) as pool:
            outcomes = list(pool.map(
                lambda _: self.app.dispatch("publish-morning-report", payload,
                                            "parallel-morning-key"), range(6)))
        self.assertEqual(sum(replayed for _, replayed in outcomes), 5)
        self.assertEqual({result["report_count"] for result, _ in outcomes}, {2})


class PerformanceTests(MorningCase):
    def test_twenty_trials_at_least_nineteen_under_150ms(self):
        self.seed_privacy_batch()
        payload = {"batch_no": "B-PRIV", "groups": [MUTUAL_GROUP, RECEPTION_GROUP],
                   "turn_group": "mutual-aid", "cap": 1,
                   "ask_group": "reception-shift"}
        self.call("trial-morning-bins", payload)  # warm connection/caches
        durations = []
        answer = None
        for _ in range(20):
            started = time.perf_counter()
            answer = self.call("trial-morning-bins", payload)
            durations.append((time.perf_counter() - started) * 1000)
        self.assertEqual(answer["narrowest_width"], 3)
        fast = sum(duration < 150 for duration in durations)
        self.assertGreaterEqual(fast, 19, f"durations={durations}")


class AliasAndShorthandTests(MorningCase):
    def test_boolean_review_shorthand_is_accepted(self):
        self.call("register-morning-batch", {"batch_no": "B-BOOL", "slips": [
            {"household": JIA, "original": "eligible"},
            {"household": YI, "original": "eligible"}]})
        sealed = self.call("seal-morning-review", {"batch_no": "B-BOOL", "review": [
            {"household": JIA, "suspended": True},
            {"household": YI, "active": True}]})
        self.assertEqual(sealed["suspended_count"], 1)
        self.assertEqual(sealed["lost_households"], [JIA])

    def test_alias_action_names_dispatch_to_same_handlers(self):
        self.seed_privacy_batch("B-ALIAS")
        view = self.call("suspension-morning-report", {
            "batch_no": "B-ALIAS", "protect": "mutual-aid",
            "groups": [MUTUAL_GROUP, RECEPTION_GROUP]})
        self.assertEqual(view["report_count"], 2)
        looked = self.call("lookup-morning-report", {"report_no": "MR-B-ALIAS-01"})
        self.assertEqual(looked["group_id"], "mutual-aid")
        trial = self.call("negotiate-widths", {
            "households": FOUR, "groups": [MUTUAL_GROUP, RECEPTION_GROUP],
            "ask_group": "reception-shift"})
        self.assertEqual(trial["narrowest_width"], 3)


class ScenarioFixtureTests(unittest.TestCase):
    def test_morning_fixture_plays_all_steps(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        app = Application(Path(directory.name) / "fixture.sqlite3", configure, ACTIONS)
        steps = load_steps(FIXTURE)
        result = play(app, steps)
        self.assertEqual(len(steps), 21)
        self.assertEqual(result["passed"], 21)

    def test_action_names_are_documented_on_the_bus(self):
        for name in ("seal-morning-review", "read-morning-batch",
                     "trial-morning-bins", "plan-morning-report",
                     "publish-morning-report", "supplement-morning-report",
                     "read-morning-report", "list-morning-reports"):
            self.assertIn(name, ACTIONS)


class HttpAndCliTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.app = Application(Path(self.directory.name) / "http.sqlite3",
                               configure, ACTIONS)
        self.api = ApiServer(("127.0.0.1", 0), self.app)
        self.addCleanup(self.api.server_close)
        worker = threading.Thread(target=self.api.serve_forever,
                                  kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.api.shutdown)

    def request(self, method, path, body=None):
        conn = HTTPConnection(*self.api.server_address, timeout=5)
        self.addCleanup(conn.close)
        data = json.dumps(body).encode() if body is not None else b"{}"
        headers = {"Content-Type": "application/json"} if body is not None else {}
        conn.request(method, path, data, headers)
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_http_discovers_and_runs_trial(self):
        status, body = self.request("GET", "/v1/actions")
        self.assertEqual(status, 200)
        self.assertIn("trial-morning-bins", body["actions"])
        payload = {"households": FOUR,
                   "groups": [MUTUAL_GROUP, RECEPTION_GROUP],
                   "ask_group": "reception-shift",
                   "privacy": "scheme"}
        status, body = self.request("POST", "/v1/actions/trial-morning-bins", payload)
        self.assertEqual(status, 200, body)
        self.assertEqual(body["result"]["narrowest_width"], 3)
        self.assertFalse(body["replayed"])

    def test_http_error_contract_for_unknown_report(self):
        status, body = self.request("POST", "/v1/actions/read-morning-report",
                                    {"report_no": "missing"})
        self.assertEqual(status, 404)
        self.assertEqual(body["error"]["code"], "morning_report_unknown")

    def test_cli_subprocess_runs_trial_and_lists_actions(self):
        db = Path(self.directory.name) / "cli.sqlite3"
        payload = json.dumps({"households": FOUR,
                              "groups": [MUTUAL_GROUP, RECEPTION_GROUP],
                              "ask_group": "reception-shift"})
        env = dict(os.environ, PYTHONPATH=str(ROOT))
        completed = subprocess.run(
            [sys.executable, "-m", "service", "--db", str(db),
             "trial-morning-bins", "--json", payload],
            cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=30)
        parsed = json.loads(completed.stdout)
        self.assertEqual(parsed["result"]["narrowest_width"], 3)
        listed = subprocess.run(
            [sys.executable, "-m", "service", "actions"],
            cwd=ROOT, env=env, check=True, capture_output=True, text=True, timeout=30)
        actions = json.loads(listed.stdout)["actions"]
        self.assertIn("supplement-morning-report", actions)


if __name__ == "__main__":
    unittest.main()
