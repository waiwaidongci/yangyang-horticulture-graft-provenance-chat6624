"""Compatibility entry point for the 停办晨报 domain.

The implementation lives in :mod:`service.domain.morning` with the pure
bin/negotiation engine in :mod:`service.domain.morning_bins`.  This module
re-exports the public surface so either import path is available.
"""
from .morning import (
    PHASE_MORNING,
    PHASE_SUPPLEMENT,
    OTHER_CHANGE,
    REASSIGNMENT,
    TITLE_ONLY,
    UNCHANGED,
    configure,
    register_batch,
    seal_review,
    read_batch,
    record_correction,
    trial_width,
    plan_report,
    verify_transcript,
    publish_report,
    supplement_report,
    read_report,
    list_reports,
    classify_consent_change,
)
from . import morning_bins
from .morning_bins import (
    ACTIVE,
    SUSPENDED,
    PRIVACY_SCHEME,
    PRIVACY_TRANSCRIPT,
    canonical_bins,
    bins_from_cuts,
    check_transcript,
    iter_partitions,
    partition_max_width,
    cell_for_count,
    resolve_plan,
    narrowest_width,
    search_schemes,
    pareto_front,
    normalize_status,
    normalize_id,
    normalize_members,
    scheme_universal_check,
)

__all__ = [
    "configure", "register_batch", "seal_review", "read_batch",
    "record_correction", "trial_width", "plan_report", "verify_transcript",
    "publish_report", "supplement_report", "read_report", "list_reports",
    "classify_consent_change", "morning_bins",
    "ACTIVE", "SUSPENDED", "PRIVACY_SCHEME", "PRIVACY_TRANSCRIPT",
    "canonical_bins", "bins_from_cuts", "check_transcript", "iter_partitions",
    "partition_max_width", "cell_for_count", "resolve_plan", "narrowest_width",
    "search_schemes", "pareto_front", "normalize_status", "normalize_id",
    "normalize_members", "scheme_universal_check",
    "PHASE_MORNING", "PHASE_SUPPLEMENT", "TITLE_ONLY", "REASSIGNMENT",
    "UNCHANGED", "OTHER_CHANGE",
]
