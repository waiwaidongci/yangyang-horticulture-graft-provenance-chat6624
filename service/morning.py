"""Top-level convenience facade for the 停办晨报 (morning report) feature.

The canonical implementation and action handlers live in
:mod:`service.domain.morning`; the pure bin/negotiation engine lives in
:mod:`service.domain.morning_bins`.  Importing this module gives direct
access to the same public API without reaching into ``service.domain``.
"""
from .domain import morning, morning_bins, morning_report  # noqa: F401
from .domain.morning import (  # noqa: F401
    PHASE_MORNING,
    PHASE_SUPPLEMENT,
    TITLE_ONLY,
    REASSIGNMENT,
    UNCHANGED,
    NO_CHANGE,
    OTHER_CHANGE,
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
    seal_batch,
    create_batch,
    get_batch,
    negotiate,
    trial,
    plan,
    post_report,
    get_report,
    supplement,
    check_privacy,
)
from .domain.morning_bins import (  # noqa: F401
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

__all__ = [name for name in list(globals()) if not name.startswith("_")]
