"""Wire each guide's actions through the same transactional operator interface."""
from . import audiences, decisions, desk, index, morning, releases


def configure(db):
    releases.configure(db)
    audiences.configure(db)
    index.configure(db)
    desk.configure(db)
    morning.configure(db)


def stage(db, data):
    return releases.stage(db, data, decisions.validate, index.write)


# Canonical 停办晨报 actions plus descriptive aliases so the same operator
# workflow is reachable under the vocabulary used in the operations brief.
MORNING_ACTIONS = {
    # Batch registration / old inquiry slips
    "register-morning-batch": morning.register_batch,
    "open-morning-batch": morning.register_batch,
    "create-morning-batch": morning.register_batch,
    "register-inquiry-slips": morning.register_batch,
    "intake-morning-slips": morning.register_batch,
    # Sealing the day's review
    "seal-morning-review": morning.seal_review,
    "seal-morning-report": morning.seal_review,
    "seal-inquiry-batch": morning.seal_review,
    "freeze-morning-review": morning.seal_review,
    "close-morning-batch": morning.seal_review,
    # Back-office readback by batch number
    "read-morning-batch": morning.read_batch,
    "get-morning-batch": morning.read_batch,
    "read-batch-review": morning.read_batch,
    "batch-review-readback": morning.read_batch,
    # Late corrections deferred to the next review
    "record-morning-correction": morning.record_correction,
    "submit-morning-correction": morning.record_correction,
    "record-late-correction": morning.record_correction,
    # Trial negotiation of bin widths
    "trial-morning-bins": morning.trial_width,
    "trial-morning-report": morning.trial_width,
    "trial-bin-width": morning.trial_width,
    "negotiate-morning-bins": morning.trial_width,
    "negotiate-bin-width": morning.trial_width,
    # Counter planning / Pareto selection (dry run)
    "plan-morning-report": morning.plan_report,
    "plan-morning-bins": morning.plan_report,
    "design-morning-bins": morning.plan_report,
    "resolve-morning-bins": morning.plan_report,
    # Formal morning publication
    "publish-morning-report": morning.publish_report,
    "post-morning-report": morning.publish_report,
    "publish-closure-report": morning.publish_report,
    "issue-morning-report": morning.publish_report,
    "suspension-morning-report": morning.publish_report,
    "seal-daily-review": morning.seal_review,
    "read-batch-conclusions": morning.read_batch,
    "dry-run-morning-report": morning.trial_width,
    "simulate-morning-report": morning.trial_width,
    "trial-report": morning.trial_width,
    "negotiate-widths": morning.trial_width,
    "choose-report-bins": morning.plan_report,
    "select-bin-partition": morning.plan_report,
    # Afternoon supplement of other groupings
    "supplement-morning-report": morning.supplement_report,
    "afternoon-morning-report": morning.supplement_report,
    "supplement-report-groups": morning.supplement_report,
    "append-morning-report": morning.supplement_report,
    "add-afternoon-groups": morning.supplement_report,
    # Report-number lookup and transcript listing
    "read-morning-report": morning.read_report,
    "get-morning-report": morning.read_report,
    "fetch-morning-report": morning.read_report,
    "read-report-by-number": morning.read_report,
    "lookup-morning-report": morning.read_report,
    "report-lookup": morning.read_report,
    "list-morning-reports": morning.list_reports,
    "list-batch-reports": morning.list_reports,
    "morning-report-transcript": morning.list_reports,
    # Privacy verification
    "verify-morning-privacy": morning.verify_transcript,
    "check-report-privacy": morning.verify_transcript,
    "check-morning-transcript": morning.verify_transcript,
    "validate-morning-transcript": morning.verify_transcript,
}

ACTIONS = {
    "open-evidence-shelf": releases.create,
    "advance-evidence-clock": releases.advance,
    "edition-change-summary": releases.edition_changes,
    "stage-graft-ledger-bundle": stage,
    "publish-graft-ledger-bundle": releases.publish,
    "register-audience": audiences.grant,
    "revoke-audience": audiences.revoke,
    "show-audience": audiences.inspect,
    "check-audience-export": audiences.check_export,
    "review-audience-transfer": audiences.review_transfer,
    "reader-epoch-history": audiences.replay_summary,
    "compare-audience-epoch": audiences.profile_change,
    "trace-graft-provenance": index.answer,
    "verify-reference": index.verify,
    "recheck-proof-set": index.compare_proof_set,
    "diagnose-graft-custody": index.reconcile,
    "compare-evidence-questions": index.compare,
    "explain-retrieved-excerpts": index.explain,
    "open-graft-transfer-question": desk.open_file,
    "refine-evidence-question": desk.follow,
    "read-current-evidence": desk.reread,
    "list-evidence-turns": desk.recent_turns,
    "record-evidence-diagnostic": desk.record_diagnostic,
    "diagnostic-run-history": desk.diagnostic_timeline,
    "prepare-evidence-copy": desk.prepare,
    "issue-evidence-copy": desk.issue,
    "withdraw-evidence-copy": desk.withdraw,
} | MORNING_ACTIONS

# Writes whose retries must be deduped by Idempotency-Key as well as by the
# natural (batch, group) uniqueness of posted reports.
REPLAY_ACTIONS = {
    "register-morning-batch", "open-morning-batch", "create-morning-batch",
    "register-inquiry-slips", "intake-morning-slips",
    "seal-morning-review", "seal-morning-report", "seal-inquiry-batch",
    "freeze-morning-review", "close-morning-batch",
    "record-morning-correction", "submit-morning-correction",
    "record-late-correction",
    "publish-morning-report", "post-morning-report",
    "publish-closure-report", "issue-morning-report",
    "suspension-morning-report", "seal-daily-review",
    "supplement-morning-report", "afternoon-morning-report",
    "supplement-report-groups", "append-morning-report",
    "add-afternoon-groups",
}
