"""停办晨报: seal daily household review batches and publish privacy-safe bins.

The operational flow implemented here mirrors the community nursery routine:

1. A batch (批号) collects the one inquiry slip (问询单) kept for every
   household that could still collect seedlings the previous day.
2. The teller selects the old slips and seals that day's recheck.  The sealed
   snapshot is immutable: it records each household's original and current
   conclusion and the number of households that actually lost eligibility.
   A title-only consent edit counts zero suspensions; a consent reassignment
   counts only the household that loses the consent.  Corrections arriving
   after sealing are deferred to the next review.
3. The counter negotiates inclusive count bins (档) for overlapping groups
   with the two shifts and posts the bin containing the sealed true count.
   The joint transcript must keep both outcomes (still collecting / stopped)
   explainable for every household.
4. The afternoon shift may supplement one or two other groupings against the
   same sealed results and the already-public ranges.  Report numbers (报号)
   always resolve back to the original roster, partition and posted range.
"""
import hashlib
import json
import re
from datetime import datetime, timezone

from ..codec import encode
from ..errors import ServiceError
from . import morning_bins as mb

TITLE_ONLY = "title_only"
REASSIGNMENT = "reassignment"
UNCHANGED = "unchanged"
NO_CHANGE = "none"
OTHER_CHANGE = "other"

PHASE_MORNING = "morning"
PHASE_SUPPLEMENT = "supplement"

_BATCH_SLUG = re.compile(r"[^A-Za-z0-9_-]+")


def configure(db):
    db.execute("""CREATE TABLE IF NOT EXISTS morning_batches (
        batch_no TEXT PRIMARY KEY,
        day TEXT,
        actor TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('open','sealed')),
        sealed_at TEXT,
        seal_data TEXT NOT NULL DEFAULT '{}',
        suspended_count INTEGER NOT NULL DEFAULT 0,
        registered_digest TEXT
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS morning_slips (
        batch_no TEXT NOT NULL REFERENCES morning_batches(batch_no),
        household TEXT NOT NULL,
        slip_id TEXT,
        original_status TEXT NOT NULL,
        consent_doc TEXT,
        consent_title TEXT,
        consent_assignee TEXT,
        slip_data TEXT NOT NULL,
        PRIMARY KEY(batch_no, household)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS morning_corrections (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        batch_no TEXT NOT NULL REFERENCES morning_batches(batch_no),
        household TEXT NOT NULL,
        payload TEXT NOT NULL,
        disposition TEXT NOT NULL DEFAULT 'deferred_next_review',
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS morning_groups (
        batch_no TEXT NOT NULL REFERENCES morning_batches(batch_no),
        group_id TEXT NOT NULL,
        label TEXT,
        members TEXT NOT NULL,
        size INTEGER NOT NULL,
        requested_width INTEGER,
        PRIMARY KEY(batch_no, group_id)
    )""")
    db.execute("""CREATE TABLE IF NOT EXISTS morning_reports (
        report_no TEXT PRIMARY KEY,
        batch_no TEXT NOT NULL REFERENCES morning_batches(batch_no),
        group_id TEXT NOT NULL,
        phase TEXT NOT NULL CHECK(phase IN ('morning','supplement')),
        seq INTEGER NOT NULL,
        label TEXT,
        roster TEXT NOT NULL,
        partition TEXT NOT NULL,
        range_lo INTEGER NOT NULL,
        range_hi INTEGER NOT NULL,
        range_width INTEGER NOT NULL,
        true_count INTEGER NOT NULL,
        plan TEXT NOT NULL,
        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
        UNIQUE(batch_no, group_id)
    )""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_morning_reports_batch
                  ON morning_reports(batch_no, seq)""")
    db.execute("""CREATE INDEX IF NOT EXISTS idx_morning_corrections_batch
                  ON morning_corrections(batch_no)""")


# ---------------------------------------------------------------------------
# Input normalization helpers
# ---------------------------------------------------------------------------

def _pick(raw, *keys, default=None):
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return default


def _batch_no(data):
    value = _pick(data, "batch_no", "batch", "batch_number", "lot", "lot_no", "批号")
    return mb.normalize_id(value, "batch number")


def _actor(data, default="counter"):
    value = _pick(data, "actor", "clerk", "teller", "operator", "user", "柜员")
    if value is None:
        return default
    return mb.normalize_id(value, "actor", maximum=96)


def _consent_view(raw):
    """Normalize a consent-form snapshot to doc/title/assignee."""
    if raw is None:
        return None
    if isinstance(raw, str):
        text = mb.normalize_id(raw, "consent document", maximum=128)
        return {"doc": text, "title": None, "assignee": None}
    if not isinstance(raw, dict):
        raise ValueError("Consent must be an object or string")
    doc = _pick(raw, "doc", "document", "consent_id", "consent_doc", "id", "document_id")
    title = _pick(raw, "title", "heading", "name")
    assignee = _pick(raw, "assignee", "recipient", "holder", "owner", "to", "grantee")
    return {
        "doc": mb.normalize_id(doc, "consent document", maximum=128) if doc is not None else None,
        "title": str(title).strip() if title is not None else None,
        "assignee": mb.normalize_id(assignee, "consent assignee") if assignee is not None else None,
    }


def classify_consent_change(old, new):
    """Classify the diff between two consent snapshots.

    A title-only edit never moves eligibility; an assignee change is a
    reassignment (改签).
    """
    old = _consent_view(old) if old is not None else None
    new = _consent_view(new) if new is not None else None
    if old is None and new is None:
        return NO_CHANGE
    if old is None or new is None:
        return OTHER_CHANGE
    old_title = (old["title"] or "").strip()
    new_title = (new["title"] or "").strip()
    old_assignee = old["assignee"]
    new_assignee = new["assignee"]
    if old_assignee is not None and new_assignee is not None and old_assignee != new_assignee:
        return REASSIGNMENT
    if old_title != new_title:
        if (old["doc"] == new["doc"] or not old["doc"] or not new["doc"]):
            return TITLE_ONLY
        return OTHER_CHANGE
    if old["doc"] != new["doc"] and old["doc"] and new["doc"]:
        return OTHER_CHANGE
    return UNCHANGED


def _slip_rows(data):
    raw_slips = _pick(data, "slips", "forms", "inquiry_slips", "inquiry_forms",
                      "tickets", "households")
    if raw_slips is None:
        return []
    if not isinstance(raw_slips, list) or not raw_slips:
        raise ValueError("slips must be a non-empty list")
    rows = []
    seen = set()
    for raw in raw_slips:
        if not isinstance(raw, dict):
            raise ValueError("Each inquiry slip must be an object")
        household = mb.normalize_id(
            _pick(raw, "household", "household_id", "id", "family", "family_id", "户"),
            "household")
        if household in seen:
            raise ValueError(f"Duplicate household slip: {household}")
        seen.add(household)
        slip_id = _pick(raw, "slip_id", "form_id", "question_file", "ticket",
                        "inquiry_id", "问询单号")
        slip_id = mb.normalize_id(slip_id, "slip id", maximum=96) if slip_id else None
        original = mb.normalize_status(
            _pick(raw, "original", "original_status", "previous_status", "previous",
                  "original_conclusion", "old_conclusion", default=mb.ACTIVE))
        consent = _consent_view(_pick(raw, "consent", "consent_form", "form",
                                      "agreement", "consent_snapshot"))
        if consent is None:
            consent = _consent_view({
                "doc": _pick(raw, "consent_doc", "consent_document"),
                "title": _pick(raw, "consent_title", "title"),
                "assignee": _pick(raw, "consent_assignee", "assignee"),
            })
        rows.append({
            "household": household,
            "slip_id": slip_id,
            "original_status": original,
            "consent": consent,
            "raw": raw,
        })
    return rows


def _review_rows(data):
    raw_review = _pick(data, "review", "results", "recheck", "reviews", "items",
                       "conclusions", "today")
    if raw_review is None:
        return []
    if isinstance(raw_review, dict):
        # Allow {household: "suspended"} shorthand.
        return [{"household": h, "conclusion": s} for h, s in raw_review.items()]
    if not isinstance(raw_review, list):
        raise ValueError("review must be a list of household results")
    rows = []
    for raw in raw_review:
        if not isinstance(raw, dict):
            raise ValueError("Each review result must be an object")
        household = mb.normalize_id(
            _pick(raw, "household", "household_id", "id", "family", "户"), "household")
        status = _pick(raw, "conclusion", "status", "result", "decision", "outcome",
                       "today_status", "today_conclusion", "领苗结论")
        if status is None:
            # Boolean shorthand: {"household": "jia", "suspended": true} or
            # {"active": false} / {"能领": true}.
            for flag_key, value in raw.items():
                normalized_key = str(flag_key).strip().lower().replace(" ", "")
                if isinstance(value, bool) and normalized_key in {
                        "suspended", "is_suspended", "stopped", "closed", "停办",
                        "已停办", "失去资格", "不能领苗"}:
                    status = mb.SUSPENDED if value else mb.ACTIVE
                    break
                if isinstance(value, bool) and normalized_key in {
                        "active", "is_active", "eligible", "can_collect",
                        "can-collect", "collectible", "照常", "照常领苗", "能领苗",
                        "还能领苗", "未停办"}:
                    status = mb.ACTIVE if value else mb.SUSPENDED
                    break
        change = _pick(raw, "change", "change_kind", "kind", "change_type")
        if change is not None:
            change = mb.normalize_id(change, "change kind", maximum=32).lower()
            change = {"title": TITLE_ONLY, "title_change": TITLE_ONLY,
                      "title-only": TITLE_ONLY, "title_only": TITLE_ONLY,
                      "reassign": REASSIGNMENT, "reassignment": REASSIGNMENT,
                      "transfer": REASSIGNMENT, "改签": REASSIGNMENT,
                      "改标题": TITLE_ONLY,
                      "none": NO_CHANGE, "unchanged": UNCHANGED,
                      "other": OTHER_CHANGE}.get(change, change)
        consent = _consent_view(_pick(raw, "consent", "consent_form", "form",
                                      "agreement", "current_consent"))
        if consent is None:
            consent = _consent_view({
                "doc": _pick(raw, "consent_doc", "consent_document"),
                "title": _pick(raw, "consent_title", "title", "new_title"),
                "assignee": _pick(raw, "consent_assignee", "assignee", "new_assignee"),
            })
        rows.append({"household": household, "conclusion": status, "change": change,
                     "consent": consent, "raw": raw})
    return rows


def _group_specs(data, universe):
    raw_groups = _pick(data, "groups", "groupings", "rosters", "reports")
    if raw_groups is None:
        return []
    if not isinstance(raw_groups, list) or not raw_groups:
        raise ValueError("groups must be a non-empty list")
    specs = []
    seen = set()
    for raw in raw_groups:
        if not isinstance(raw, dict):
            raise ValueError("Each group must be an object")
        group_id = mb.normalize_id(
            _pick(raw, "group_id", "group", "id", "name", "key", "分组"), "group id")
        if group_id in seen:
            raise ValueError(f"Duplicate group in request: {group_id}")
        seen.add(group_id)
        members = mb.normalize_members(
            _pick(raw, "members", "roster", "households", "families", "名单"))
        unknown = [h for h in members if h not in set(universe)]
        if unknown:
            raise ValueError(f"Group {group_id} lists households not in batch: {unknown}")
        spec = {"group_id": group_id, "members": members}
        label = _pick(raw, "label", "title", "name_cn", "组名")
        if label is not None:
            spec["label"] = str(label)[:120]
        width = _pick(raw, "max_width", "width_limit", "acceptable_width", "width",
                      "档宽上限")
        if width is not None:
            if type(width) is not int or width < 0:
                raise ValueError("max_width must be a non-negative integer")
            spec["max_width"] = width
        bins = _pick(raw, "bins", "partition", "ranges", "分档")
        if bins is not None:
            spec["bins"] = mb.canonical_bins(len(members), bins)
        specs.append(spec)
    return specs


# ---------------------------------------------------------------------------
# Storage helpers
# ---------------------------------------------------------------------------

def _get_batch(db, batch_no):
    row = db.execute("SELECT * FROM morning_batches WHERE batch_no=?",
                     (batch_no,)).fetchone()
    if row is None:
        raise ServiceError(404, "morning_batch_unknown",
                           f"No morning batch numbered {batch_no}")
    return dict(row)


def _store_slips(db, batch_no, slips):
    for slip in slips:
        consent = slip["consent"] or {}
        db.execute("""INSERT INTO morning_slips
                      (batch_no, household, slip_id, original_status, consent_doc,
                       consent_title, consent_assignee, slip_data)
                      VALUES(?,?,?,?,?,?,?,?)
                      ON CONFLICT(batch_no, household) DO UPDATE SET
                        slip_id=excluded.slip_id,
                        original_status=excluded.original_status,
                        consent_doc=excluded.consent_doc,
                        consent_title=excluded.consent_title,
                        consent_assignee=excluded.consent_assignee,
                        slip_data=excluded.slip_data""",
                   (batch_no, slip["household"], slip["slip_id"], slip["original_status"],
                    consent.get("doc"), consent.get("title"), consent.get("assignee"),
                    encode(slip["raw"])))


def _slip_map(db, batch_no):
    rows = db.execute("SELECT * FROM morning_slips WHERE batch_no=? ORDER BY rowid",
                      (batch_no,)).fetchall()
    result = {}
    for row in rows:
        item = dict(row)
        item["consent"] = ({"doc": item["consent_doc"], "title": item["consent_title"],
                            "assignee": item["consent_assignee"]}
                           if (item["consent_doc"] or item["consent_title"]
                               or item["consent_assignee"]) else None)
        result[item["household"]] = item
    return result


def _universe(db, batch):
    if batch["status"] == "sealed":
        sealed = json.loads(batch["seal_data"] or "{}")
        households = [row["household"] for row in sealed.get("households", [])]
        if households:
            return households
    rows = db.execute("SELECT household FROM morning_slips WHERE batch_no=? ORDER BY rowid",
                      (batch["batch_no"],)).fetchall()
    return [row["household"] for row in rows]


def _sealed_truth(batch):
    sealed = json.loads(batch["seal_data"] or "{}")
    return {row["household"]: row["today"] == mb.SUSPENDED
            for row in sealed.get("households", [])}


def _public_report(row):
    partition = json.loads(row["partition"])
    return {
        "report_no": row["report_no"],
        "report_id": row["report_no"],
        "number": row["report_no"],
        "batch_no": row["batch_no"],
        "group_id": row["group_id"],
        "group": row["group_id"],
        "label": row["label"],
        "phase": row["phase"],
        "seq": row["seq"],
        "roster": json.loads(row["roster"]),
        "members": json.loads(row["roster"]),
        "partition": partition,
        "bins": partition,
        "posted_range": {"lo": row["range_lo"], "hi": row["range_hi"],
                         "width": row["range_width"]},
        "range": [row["range_lo"], row["range_hi"]],
        "posted_at": row["created_at"],
        "plan": json.loads(row["plan"] or "{}"),
    }


def _report_rows(db, batch_no):
    return db.execute("""SELECT * FROM morning_reports WHERE batch_no=?
                         ORDER BY seq, rowid""", (batch_no,)).fetchall()


def _public_transcript(db, batch_no):
    return [_public_report(row) for row in _report_rows(db, batch_no)]


def _fixed_constraints(db, batch_no, exclude_group=None):
    constraints = []
    for row in _report_rows(db, batch_no):
        if exclude_group is not None and row["group_id"] == exclude_group:
            continue
        constraints.append((json.loads(row["roster"]), row["range_lo"], row["range_hi"]))
    return constraints


def _report_view(db, batch, created=None, already=None, plan_diagnosis=None):
    reports = _public_transcript(db, batch["batch_no"])
    sealed = json.loads(batch["seal_data"] or "{}") if batch["status"] == "sealed" else {}
    if sealed.get("households"):
        households = sealed["households"]
    else:
        households = [{"household": item["household"], "slip_id": item["slip_id"],
                       "original": mb.normalize_status(item["original_status"]),
                       "today": None, "consent_before": item.get("consent")}
                      for item in _slip_map(db, batch["batch_no"]).values()]
    corrections = [dict(row) for row in db.execute(
        "SELECT id, household, payload, disposition, created_at FROM morning_corrections "
        "WHERE batch_no=? ORDER BY id", (batch["batch_no"],)).fetchall()]
    for correction in corrections:
        correction["correction"] = json.loads(correction.pop("payload"))
    view = {
        "batch_no": batch["batch_no"],
        "status": batch["status"],
        "day": batch["day"],
        "actor": batch["actor"],
        "sealed_at": batch["sealed_at"],
        "household_count": len(households),
        "suspended_count": batch["suspended_count"],
        "lost_households": sealed.get("lost_households", []),
        "households": households,
        "deferred_corrections": corrections,
        "reports": reports,
        "report_count": len(reports),
        "morning_reports": [r for r in reports if r["phase"] == PHASE_MORNING],
        "supplement_reports": [r for r in reports if r["phase"] == PHASE_SUPPLEMENT],
    }
    if created is not None:
        view["created_reports"] = created
    if already is not None:
        view["already_posted_groups"] = already
    if plan_diagnosis is not None:
        view["plan"] = plan_diagnosis
    return view


# ---------------------------------------------------------------------------
# Batch registration and sealing
# ---------------------------------------------------------------------------

def register_batch(db, data):
    batch_no = _batch_no(data)
    actor = _actor(data)
    day = _pick(data, "day", "review_day", "date", "business_day")
    if day is not None:
        day = str(day)[:40]
    slips = _slip_rows(data)
    digest = encode({"batch_no": batch_no, "day": day, "actor": actor,
                     "slips": [{"household": s["household"], "slip_id": s["slip_id"],
                               "original": s["original_status"], "consent": s["consent"]}
                              for s in slips]})
    existing = db.execute("SELECT * FROM morning_batches WHERE batch_no=?",
                          (batch_no,)).fetchone()
    if existing is not None:
        row = dict(existing)
        if row["status"] == "sealed":
            raise ServiceError(409, "morning_batch_sealed",
                               "Batch is sealed; register corrections for the next review")
        if row["registered_digest"] and row["registered_digest"] != digest:
            raise ServiceError(409, "morning_batch_conflict",
                               "Batch number already registered with different slips")
        _store_slips(db, batch_no, slips)
        return {"batch_no": batch_no, "status": "open", "day": day, "actor": actor,
                "household_count": len(_slip_map(db, batch_no)),
                "households": [{"household": item["household"], "slip_id": item["slip_id"],
                                "original_status": item["original_status"],
                                "consent": item.get("consent")}
                               for item in _slip_map(db, batch_no).values()],
                "already_registered": True}
    db.execute("""INSERT INTO morning_batches
                  (batch_no, day, actor, status, seal_data, suspended_count, registered_digest)
                  VALUES(?,?,?,'open','{}',0,?)""",
               (batch_no, day, actor, digest))
    _store_slips(db, batch_no, slips)
    return {"batch_no": batch_no, "status": "open", "day": day, "actor": actor,
            "household_count": len(slips),
            "households": [_slip_summary(s) for s in slips],
            "registered": True}


def _slip_summary(slip):
    return {"household": slip["household"], "slip_id": slip["slip_id"],
            "original_status": slip["original_status"], "consent": slip["consent"]}


def _build_seal_row(slip, review):
    household = slip["household"]
    old_status = mb.normalize_status(slip["original_status"])
    old_consent = slip.get("consent")
    current_consent = review["consent"] if review is not None else None
    change_kind = review["change"] if review is not None and review["change"] else None
    if change_kind is None or change_kind not in {
            TITLE_ONLY, REASSIGNMENT, UNCHANGED, NO_CHANGE, OTHER_CHANGE}:
        change_kind = classify_consent_change(old_consent, current_consent)
    explicit = review["conclusion"] if review is not None else None
    if explicit is not None:
        today = mb.normalize_status(explicit)
    else:
        today = old_status
        if change_kind == REASSIGNMENT and current_consent is not None:
            new_assignee = current_consent.get("assignee")
            old_assignee = (old_consent or {}).get("assignee")
            if new_assignee == household and old_assignee != household:
                today = mb.ACTIVE
            elif old_assignee == household and new_assignee != household:
                today = mb.SUSPENDED
    document_changed = classify_consent_change(old_consent, current_consent) in {
        TITLE_ONLY, REASSIGNMENT, OTHER_CHANGE}
    conclusion_changed = today != old_status
    return {
        "household": household,
        "slip_id": slip.get("slip_id"),
        "original": old_status,
        "original_conclusion": old_status,
        "today": today,
        "current_conclusion": today,
        "status": today,
        "document_changed": document_changed,
        "conclusion_changed": conclusion_changed,
        "changed": conclusion_changed,
        "change_kind": change_kind,
        "consent_before": old_consent,
        "consent_after": current_consent,
        "lost_eligibility": old_status == mb.ACTIVE and today == mb.SUSPENDED,
        "gained_eligibility": old_status == mb.SUSPENDED and today == mb.ACTIVE,
    }


def seal_review(db, data):
    batch_no = _batch_no(data)
    actor = _actor(data)
    inline_slips = _slip_rows(data)
    batch = db.execute("SELECT * FROM morning_batches WHERE batch_no=?",
                       (batch_no,)).fetchone()
    if batch is None:
        if not inline_slips:
            raise ServiceError(404, "morning_batch_unknown",
                               f"No morning batch numbered {batch_no}")
        day = _pick(data, "day", "review_day", "date")
        db.execute("""INSERT INTO morning_batches
                      (batch_no, day, actor, status, seal_data, suspended_count)
                      VALUES(?,?,?,'open','{}',0)""",
                   (batch_no, str(day)[:40] if day else None, actor))
        _store_slips(db, batch_no, inline_slips)
        batch = _get_batch(db, batch_no)
    else:
        batch = dict(batch)
        if inline_slips:
            _store_slips(db, batch_no, inline_slips)
        if batch["actor"] != actor and _pick(data, "actor") is not None:
            # The sealing teller is recorded on the sealed snapshot; the batch
            # owner remains the registering counter.
            pass

    if batch["status"] == "sealed":
        stored = json.loads(batch["seal_data"] or "{}")
        request_digest = encode({"batch_no": batch_no, "review": _review_rows(data),
                                 "selected": _pick(data, "selected")})
        if stored.get("request_digest") == request_digest:
            return {**stored, "already_sealed": True, "replayed_natural": True}
        raise ServiceError(409, "morning_batch_sealed",
                           "This batch review is already sealed; later corrections "
                           "belong to the next review")

    slips = _slip_map(db, batch_no)
    review_rows = _review_rows(data)
    review_map = {row["household"]: row for row in review_rows}

    selected_raw = _pick(data, "selected", "selected_slips", "chosen", "selections")
    if selected_raw is None:
        selected_households = list(slips.keys())
    else:
        if not isinstance(selected_raw, list) or not selected_raw:
            raise ValueError("selected must be a non-empty list of slip/household ids")
        selected_households = []
        for item in selected_raw:
            token = mb.normalize_id(item, "selected slip")
            if token in slips:
                selected_households.append(token)
            else:
                match = [h for h, s in slips.items() if s.get("slip_id") == token]
                if not match:
                    raise ServiceError(422, "selected_slip_unknown",
                                       f"Selected slip {token} is not on this batch")
                selected_households.append(match[0])
        if len(set(selected_households)) != len(selected_households):
            raise ValueError("selected contains duplicate slips")

    missing = [h for h in selected_households if h not in review_map
               and review_rows]
    if review_rows and missing:
        raise ServiceError(422, "review_incomplete",
                           f"Today's recheck is missing households: {missing}")
    if not review_rows:
        # Allow sealing directly from slip payloads that already carry today's
        # conclusion/consent (e.g. a compact one-call submission).
        for slip in slips.values():
            raw = json.loads(slip["slip_data"])
            if raw.get("conclusion") or raw.get("today") or raw.get("consent"):
                review_map[slip["household"]] = {
                    "household": slip["household"],
                    "conclusion": raw.get("conclusion") or raw.get("today") or raw.get("status"),
                    "change": raw.get("change") or raw.get("change_kind"),
                    "consent": _consent_view(raw.get("consent") or {
                        "doc": raw.get("consent_doc"), "title": raw.get("consent_title"),
                        "assignee": raw.get("consent_assignee")}),
                }
    missing = [h for h in selected_households if h not in review_map]
    if missing:
        raise ServiceError(422, "review_incomplete",
                           f"Today's recheck is missing households: {missing}")

    households = [_build_seal_row(slips[h], review_map[h]) for h in selected_households]
    suspended_count = sum(1 for row in households if row["today"] == mb.SUSPENDED)
    lost_count = sum(1 for row in households if row["lost_eligibility"])
    result = {
        "batch_no": batch_no,
        "actor": actor,
        "status": "sealed",
        "household_count": len(households),
        "suspended_count": suspended_count,
        "lost_count": lost_count,
        "lost_households": [row["household"] for row in households if row["lost_eligibility"]],
        "suspended_households": [row["household"] for row in households
                                  if row["today"] == mb.SUSPENDED],
        "title_only_changes": [row["household"] for row in households
                                if row["change_kind"] == TITLE_ONLY],
        "reassignments": [row["household"] for row in households
                          if row["change_kind"] == REASSIGNMENT],
        "households": households,
        "deferred_correction_count": db.execute(
            "SELECT COUNT(*) FROM morning_corrections WHERE batch_no=?",
            (batch_no,)).fetchone()[0],
        "request_digest": encode({"batch_no": batch_no,
                                 "review": review_rows,
                                 "selected": selected_raw}),
    }
    db.execute("""UPDATE morning_batches
                  SET status='sealed', sealed_at=CURRENT_TIMESTAMP, seal_data=?,
                      suspended_count=?, actor=?
                  WHERE batch_no=?""",
               (encode(result), suspended_count, actor, batch_no))
    return {key: value for key, value in result.items() if key != "request_digest"}


def read_batch(db, data):
    batch_no = _batch_no(data)
    batch = _get_batch(db, batch_no)
    return _report_view(db, batch)


def record_correction(db, data):
    batch_no = _batch_no(data)
    batch = _get_batch(db, batch_no)
    household = mb.normalize_id(_pick(data, "household", "household_id", "id", "户"),
                                "household")
    universe = _universe(db, batch)
    if universe and household not in universe:
        raise ServiceError(422, "household_unknown",
                           f"Household {household} is not on batch {batch_no}")
    correction = _pick(data, "correction", "payload", "change", "update", "订正")
    if correction is None:
        correction = {key: value for key, value in data.items()
                      if key not in {"batch_no", "batch", "actor", "household",
                                     "household_id", "id", "request_id"}}
    cursor = db.execute("""INSERT INTO morning_corrections
                           (batch_no, household, payload, disposition)
                           VALUES(?,?,?, 'deferred_next_review')""",
                        (batch_no, household, encode(correction)))
    return {"correction_id": cursor.lastrowid, "batch_no": batch_no,
            "household": household, "disposition": "deferred_next_review",
            "sealed_result_changed": False,
            "message": "Correction is kept for the next review; the sealed result is unchanged"}


# ---------------------------------------------------------------------------
# Trial / planning (pure computation over sealed state)
# ---------------------------------------------------------------------------

def _planning_context(db, data, require_sealed=False):
    batch_no = None
    batch = None
    if _pick(data, "batch_no", "batch", "batch_number", "lot") is not None:
        batch_no = _batch_no(data)
        batch = _get_batch(db, batch_no)
        if require_sealed and batch["status"] != "sealed":
            raise ServiceError(409, "morning_batch_not_sealed",
                               "Seal the day's review before planning reports")
    inline_universe = _pick(data, "households", "universe", "families", "all_households")
    if batch is not None:
        universe = _universe(db, batch)
        truth = _sealed_truth(batch) if batch["status"] == "sealed" else None
        fixed = _fixed_constraints(db, batch_no) if _pick(
            data, "include_existing", default=True) else []
    else:
        if not inline_universe:
            raise ValueError("Provide batch_no or an inline households list")
        universe = mb.normalize_members(inline_universe)
        truth = mb.truth_map(data["truth"]) if data.get("truth") is not None else None
        fixed = []
        for existing in _pick(data, "existing", "fixed_ranges", "posted", default=[]) or []:
            members = _pick(existing, "members", "roster", "households")
            lo = _pick(existing, "lo", "lower", default=None)
            hi = _pick(existing, "hi", "upper", default=None)
            if lo is None or hi is None:
                rng = _pick(existing, "range", "posted_range")
                if isinstance(rng, (list, tuple)) and len(rng) == 2:
                    lo, hi = rng
                elif isinstance(rng, dict):
                    lo, hi = rng.get("lo"), rng.get("hi")
            fixed.append((mb.normalize_members(members), lo, hi))
    if data.get("truth") is not None and batch is not None:
        truth = mb.truth_map(data["truth"])
    return batch_no, batch, universe, truth, fixed


def _privacy_mode(data, default):
    mode = _pick(data, "privacy", "privacy_mode", "safety", "guarantee")
    if mode is None:
        return default
    mode = str(mode).strip().lower()
    aliases = {"universal": mb.PRIVACY_SCHEME, "scheme": mb.PRIVACY_SCHEME,
               "all_outcomes": mb.PRIVACY_SCHEME, "无论": mb.PRIVACY_SCHEME,
               "actual": mb.PRIVACY_TRANSCRIPT, "transcript": mb.PRIVACY_TRANSCRIPT,
               "sealed": mb.PRIVACY_TRANSCRIPT, "actual_outcome": mb.PRIVACY_TRANSCRIPT}
    if mode in aliases:
        return aliases[mode]
    raise ValueError(f"Unknown privacy mode: {mode}")


def trial_width(db, data):
    import time
    batch_no, batch, universe, truth, fixed = _planning_context(db, data)
    specs = _group_specs(data, universe)
    if not specs:
        raise ValueError("Trial needs at least one group")
    ask_group = mb.normalize_id(
        _pick(data, "ask_group", "target_group", "query_group", "other_group",
              "ask", "target"), "ask group")
    turn_group = _pick(data, "turn_group", "self_group", "setting_group", "cap_group")
    cap = _pick(data, "cap", "width_cap", "upper_bound", "limit")
    if cap is not None and type(cap) is not int or (cap is not None and cap < 0):
        raise ValueError("cap must be a non-negative integer")
    if cap is not None:
        if turn_group is None:
            if len(specs) == 2:
                turn_group = next(s["group_id"] for s in specs if s["group_id"] != ask_group)
            else:
                turn_group = ask_group
        turn_group = mb.normalize_id(turn_group, "turn group")
        for spec in specs:
            if spec["group_id"] == turn_group:
                spec["max_width"] = cap
        if turn_group != ask_group and not any(s["group_id"] == ask_group for s in specs):
            raise ValueError(f"Unknown ask group {ask_group!r}")
    if not any(s["group_id"] == ask_group for s in specs):
        raise ValueError(f"Trial asks about unknown group {ask_group!r}")
    privacy = _privacy_mode(data, mb.PRIVACY_SCHEME)
    started = time.perf_counter()
    answer = mb.narrowest_width(universe, specs, ask_group, truth=truth,
                                fixed=fixed, privacy=privacy)
    elapsed_ms = round((time.perf_counter() - started) * 1000, 3)
    answer["duration_ms"] = elapsed_ms
    answer["batch_no"] = batch_no
    answer["privacy_mode"] = privacy
    answer["universe"] = universe
    return answer


def plan_report(db, data):
    batch_no, batch, universe, truth, fixed = _planning_context(db, data, require_sealed=False)
    specs = _group_specs(data, universe)
    if not specs:
        raise ValueError("Planning needs at least one group")
    protect = _pick(data, "protect", "priority_group", "prefer", "保")
    if protect is not None:
        protect = mb.normalize_id(protect, "protect group")
    privacy = _privacy_mode(data, mb.PRIVACY_SCHEME if not fixed else mb.PRIVACY_TRANSCRIPT)
    diagnosis = mb.resolve_plan(universe, specs, truth=truth, fixed=fixed,
                                 privacy=privacy, protect=protect)
    diagnosis["batch_no"] = batch_no
    diagnosis["universe"] = universe
    diagnosis["existing_public_ranges"] = [
        {"members": list(members), "lo": lo, "hi": hi} for members, lo, hi in fixed]
    return diagnosis


def verify_transcript(db, data):
    batch_no, batch, universe, truth, fixed = _planning_context(db, data)
    constraints = list(fixed)
    raw_constraints = _pick(data, "constraints", "ranges", "reports")
    if raw_constraints:
        for item in raw_constraints:
            members = _pick(item, "members", "roster", "households")
            lo = _pick(item, "lo", "lower")
            hi = _pick(item, "hi", "upper")
            if lo is None:
                rng = _pick(item, "range", "posted_range")
                if isinstance(rng, (list, tuple)):
                    lo, hi = rng
                elif isinstance(rng, dict):
                    lo, hi = rng["lo"], rng["hi"]
            constraints.append((mb.normalize_members(members), lo, hi))
    if not constraints and batch is not None:
        constraints = [(json.loads(r["roster"]), r["range_lo"], r["range_hi"])
                       for r in _report_rows(db, batch_no)]
    check = mb.check_transcript(universe, constraints)
    return {"batch_no": batch_no, "private": check["private"],
            "consistent": check["consistent"], "leaks": check["leaks"],
            "feasible_assignments": check["feasible_assignments"],
            "households": check["households"]}


# ---------------------------------------------------------------------------
# Posting (morning publication and afternoon supplementation share one core)
# ---------------------------------------------------------------------------

def _slug(batch_no):
    slug = _BATCH_SLUG.sub("-", batch_no).strip("-")[:24]
    if slug:
        return slug
    return "B" + hashlib.sha256(batch_no.encode("utf-8")).hexdigest()[:8]


def _post_reports(db, data, forced_phase=None, max_groups=None):
    batch_no = _batch_no(data)
    actor = _actor(data)
    batch = _get_batch(db, batch_no)
    if batch["status"] != "sealed":
        raise ServiceError(409, "morning_batch_not_sealed",
                           "Seal the batch review before posting a morning report")
    universe = _universe(db, batch)
    truth = _sealed_truth(batch)
    specs = _group_specs(data, universe)
    if not specs:
        raise ValueError("Posting needs at least one group")
    if max_groups is not None and len(specs) > max_groups:
        raise ServiceError(422, "too_many_groups",
                           f"Each report call may cover at most {max_groups} groups")

    existing_rows = _report_rows(db, batch_no)
    existing_by_group = {row["group_id"]: row for row in existing_rows}
    already = []
    new_specs = []
    for spec in specs:
        row = existing_by_group.get(spec["group_id"])
        if row is None:
            new_specs.append(spec)
            continue
        stored_roster = json.loads(row["roster"])
        if stored_roster != spec["members"]:
            raise ServiceError(409, "group_roster_conflict",
                               f"Group {spec['group_id']} was already posted with another roster")
        if "bins" in spec:
            stored_partition = json.loads(row["partition"])
            if stored_partition != spec["bins"]:
                raise ServiceError(409, "group_already_reported",
                                   f"Group {spec['group_id']} already has an immutable report")
        already.append(spec["group_id"])

    created = []
    diagnosis = None
    if new_specs:
        fixed = _fixed_constraints(db, batch_no)
        has_history = bool(existing_rows)
        default_privacy = mb.PRIVACY_TRANSCRIPT if has_history or forced_phase == PHASE_SUPPLEMENT \
            else mb.PRIVACY_SCHEME
        privacy = _privacy_mode(data, default_privacy)
        protect = _pick(data, "protect", "priority_group", "prefer", "保")
        if protect is not None:
            protect = mb.normalize_id(protect, "protect group")
        diagnosis = mb.resolve_plan(universe, new_specs, truth=truth, fixed=fixed,
                                    privacy=privacy, protect=protect)
        if not diagnosis["feasible"] or diagnosis["selected"] is None:
            raise ServiceError(409, "no_suitable_partition",
                               "No partition keeps every household explainable in both states",
                               details={"diagnosis": diagnosis,
                                        "hint": "Relax a width cap or let the counter protect one side"})
        selected = diagnosis["selected"]
        next_seq = db.execute(
            "SELECT COALESCE(MAX(seq), 0) FROM morning_reports WHERE batch_no=?",
            (batch_no,)).fetchone()[0]
        slug = _slug(batch_no)
        phase = forced_phase or (_pick(data, "phase") or
                                 (PHASE_SUPPLEMENT if has_history else PHASE_MORNING))
        if phase not in {PHASE_MORNING, PHASE_SUPPLEMENT}:
            raise ValueError("phase must be 'morning' or 'supplement'")
        # The persisted report record is the public artifact: keep width and
        # verification metadata but never the exact sealed counts of the
        # alternative frontier schemes (those stay inside the counter).
        frontier_public = [
            {key: scheme[key] for key in
             ("signature", "partitions", "widths", "excess", "universal_ok")}
            for scheme in diagnosis["frontier"]]
        for spec in new_specs:
            gid = spec["group_id"]
            bins = selected["partitions"][gid]
            posted = selected["posted"][gid]
            lo, hi = posted["range"]
            width = hi - lo
            next_seq += 1
            report_no = f"MR-{slug}-{next_seq:02d}"
            plan_meta = {
                "requested_width": spec.get("max_width"),
                "protect": diagnosis.get("protect"),
                "conflict": diagnosis["conflict"],
                "selection": diagnosis["selection"],
                "privacy_mode": diagnosis["privacy_mode"],
                "widest_width": selected["widths"][gid],
                "excess_households": selected["excess"][gid],
                "privacy": selected["privacy"],
                "universal_ok": selected["universal_ok"],
                "frontier": frontier_public,
            }
            db.execute("""INSERT INTO morning_groups
                          (batch_no, group_id, label, members, size, requested_width)
                          VALUES(?,?,?,?,?,?)
                          ON CONFLICT(batch_no, group_id) DO UPDATE SET
                            label=excluded.label, members=excluded.members, size=excluded.size,
                            requested_width=excluded.requested_width""",
                       (batch_no, gid, spec.get("label"), encode(spec["members"]),
                        len(spec["members"]), spec.get("max_width")))
            db.execute("""INSERT INTO morning_reports
                          (report_no, batch_no, group_id, phase, seq, label, roster, partition,
                           range_lo, range_hi, range_width, true_count, plan)
                          VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                       (report_no, batch_no, gid, phase, next_seq, spec.get("label"),
                        encode(spec["members"]), encode(bins), lo, hi, width,
                        posted["count"], encode(plan_meta)))
            created.append(report_no)

    # Final whole-transcript verification against the actual visible report.
    all_reports = _report_rows(db, batch_no)
    final_constraints = [(json.loads(r["roster"]), r["range_lo"], r["range_hi"])
                         for r in all_reports]
    final_check = mb.check_transcript(universe, final_constraints)
    if not final_check["private"]:
        # Never commit a transcript that reveals a household's state.
        raise ServiceError(409, "report_privacy_failure",
                           "The resulting transcript would reveal a household status",
                           details={"check": final_check})

    batch = _get_batch(db, batch_no)
    view = _report_view(db, batch, created=created, already=already,
                        plan_diagnosis=diagnosis)
    view["privacy_check"] = final_check
    view["actor"] = actor
    return view


def publish_report(db, data):
    return _post_reports(db, data, forced_phase=PHASE_MORNING, max_groups=None)


def supplement_report(db, data):
    return _post_reports(db, data, forced_phase=PHASE_SUPPLEMENT, max_groups=2)


def read_report(db, data):
    report_no = mb.normalize_id(
        _pick(data, "report_no", "report_id", "number", "id", "报号", "report_number"),
        "report number", maximum=96)
    row = db.execute("SELECT * FROM morning_reports WHERE report_no=?",
                     (report_no,)).fetchone()
    if row is None:
        raise ServiceError(404, "morning_report_unknown",
                           f"No morning report numbered {report_no}")
    return _public_report(row)


def list_reports(db, data):
    batch_no = _batch_no(data)
    _get_batch(db, batch_no)
    return {"batch_no": batch_no, "reports": _public_transcript(db, batch_no),
            "report_count": db.execute(
                "SELECT COUNT(*) FROM morning_reports WHERE batch_no=?",
                (batch_no,)).fetchone()[0]}


# ---------------------------------------------------------------------------
# Short aliases for direct Python callers / alternate vocabulary
# ---------------------------------------------------------------------------

seal_batch = seal_review
create_batch = register_batch
open_batch = register_batch
get_batch = read_batch
read_batch_review = read_batch
negotiate_trial = trial_width
trial = trial_width
negotiate = trial_width
plan = plan_report
post_report = publish_report
get_report = read_report
list_batch_reports = list_reports
check_privacy = verify_transcript
record_correction_action = record_correction
supplement = supplement_report
