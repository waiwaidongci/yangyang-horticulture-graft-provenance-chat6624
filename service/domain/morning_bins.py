"""Pure bin-partition negotiation and joint privacy checks for the 停办晨报.

The morning report serves overlapping household groups (for example the
mutual-aid group ``{甲,乙,丙}`` and the seedling reception shift
``{乙,丙,丁}``).  A group of size ``n`` reports a count of suspended
households as one inclusive bin ``[lo, hi]`` of a partition of the integer
range ``0..n``.  The bin width is ``hi - lo`` (the number of households the
two endpoints differ by); a singleton bin has width ``0``.

All functions here are side-effect free and deliberately fast: the
four-household/two-group trial loop must stay far below the 150 ms budget.
"""
from itertools import product
import unicodedata

ACTIVE = "active"
SUSPENDED = "suspended"

#: Privacy guarantee evaluated for every possible batch outcome.
PRIVACY_SCHEME = "scheme"
#: Privacy guarantee evaluated only for the sealed actual outcome.
PRIVACY_TRANSCRIPT = "transcript"

_STATUS_ALIASES = {
    "active": ACTIVE,
    "eligible": ACTIVE,
    "can-collect": ACTIVE,
    "can_collect": ACTIVE,
    "collectible": ACTIVE,
    "collectable": ACTIVE,
    "ok": ACTIVE,
    "normal": ACTIVE,
    "running": ACTIVE,
    "照常": ACTIVE,
    "照常领苗": ACTIVE,
    "还能领苗": ACTIVE,
    "能领苗": ACTIVE,
    "领苗": ACTIVE,
    "未停办": ACTIVE,
    "在领": ACTIVE,
    "suspended": SUSPENDED,
    "suspend": SUSPENDED,
    "stopped": SUSPENDED,
    "stop": SUSPENDED,
    "closed": SUSPENDED,
    "closure": SUSPENDED,
    "halted": SUSPENDED,
    "unavailable": SUSPENDED,
    "revoked": SUSPENDED,
    "lost": SUSPENDED,
    "停办": SUSPENDED,
    "停办了": SUSPENDED,
    "已停办": SUSPENDED,
    "不能领苗": SUSPENDED,
    "失去资格": SUSPENDED,
    "失去领苗资格": SUSPENDED,
    "不领苗": SUSPENDED,
}


def normalize_status(value):
    """Normalize a reviewer conclusion to ``active`` or ``suspended``."""
    if isinstance(value, bool):
        return SUSPENDED if value else ACTIVE
    if isinstance(value, int):
        if value == 0:
            return ACTIVE
        if value == 1:
            return SUSPENDED
        raise ValueError(f"Unknown seedling conclusion: {value!r}")
    if not isinstance(value, str):
        raise ValueError(f"Unknown seedling conclusion: {value!r}")
    key = unicodedata.normalize("NFC", value).strip().lower()
    if key in _STATUS_ALIASES:
        return _STATUS_ALIASES[key]
    compact = key.replace(" ", "")
    if compact in _STATUS_ALIASES:
        return _STATUS_ALIASES[compact]
    raise ValueError(f"Unknown seedling conclusion: {value!r}")


def normalize_id(value, field="identifier", maximum=64):
    """Normalize a household/group/batch identifier (CJK ids are allowed)."""
    if not isinstance(value, str):
        raise ValueError(f"Expected a string {field}")
    text = unicodedata.normalize("NFC", value).strip()
    if not text or len(text) > maximum:
        raise ValueError(f"{field} must be 1–{maximum} characters")
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in text):
        raise ValueError(f"{field} contains control characters")
    return text


def normalize_members(value):
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError("Group roster must be a non-empty list of households")
    members = [normalize_id(item, "household") for item in value]
    if len(set(members)) != len(members):
        raise ValueError("Group roster contains duplicate households")
    return members


def canonical_bins(size, bins):
    """Validate a partition of ``0..size`` into ordered inclusive bins.

    Returns the canonical list of ``{"lo": int, "hi": int}`` bins.
    """
    if type(size) is not int or size < 0:
        raise ValueError("Group size must be a non-negative integer")
    if not isinstance(bins, (list, tuple)) or not bins:
        raise ValueError("A partition needs at least one bin")
    canonical = []
    expected_lo = 0
    for raw in bins:
        if isinstance(raw, dict):
            try:
                lo, hi = raw["lo"], raw["hi"]
            except KeyError as exc:
                raise ValueError("Each bin needs lo and hi") from exc
        elif isinstance(raw, (list, tuple)) and len(raw) == 2:
            lo, hi = raw
        else:
            raise ValueError("Each bin must be [lo, hi] or {'lo', 'hi'}")
        if type(lo) is not int or type(hi) is not int or lo != expected_lo or hi < lo:
            raise ValueError(
                f"Bins must be consecutive inclusive ranges starting at {expected_lo}"
            )
        if hi > size:
            raise ValueError(f"Bin endpoint {hi} exceeds group size {size}")
        canonical.append({"lo": lo, "hi": hi})
        expected_lo = hi + 1
    if canonical[-1]["hi"] != size:
        raise ValueError(f"Partition must cover every count through {size}")
    return canonical


def bins_from_cuts(size, cuts):
    """Build bins from internal cut positions (a cut at ``c`` starts a bin at ``c``)."""
    if cuts is None:
        cuts = []
    if not isinstance(cuts, (list, tuple, set)):
        raise ValueError("cuts must be a list of positions")
    positions = sorted({normalize_id(c, "cut") if isinstance(c, str) else c for c in cuts})
    for cut in positions:
        if type(cut) is not int or not 1 <= cut <= size:
            raise ValueError(f"Cut position {cut!r} is outside 1..{size}")
    starts = [0] + positions + [size + 1]
    return [{"lo": starts[i], "hi": starts[i + 1] - 1} for i in range(len(starts) - 1)]


def partition_max_width(bins):
    return max(bin_["hi"] - bin_["lo"] for bin_ in bins)


def iter_partitions(size, max_width=None):
    """Yield every ordered partition of counts ``0..size``.

    With ``max_width`` set, only partitions whose widest bin is at most that
    width are yielded.  There are ``2**size`` raw partitions, which is tiny for
    the community-nursery group sizes used here.
    """
    if type(size) is not int or size < 0:
        raise ValueError("Group size must be a non-negative integer")
    if max_width is not None and (type(max_width) is not int or max_width < 0):
        raise ValueError("max_width must be a non-negative integer")
    for mask in range(1 << size):
        starts = [0]
        for cut in range(1, size + 1):
            if (mask >> (cut - 1)) & 1:
                starts.append(cut)
        starts.append(size + 1)
        bins = [{"lo": starts[i], "hi": starts[i + 1] - 1}
                for i in range(len(starts) - 1)]
        if max_width is None or partition_max_width(bins) <= max_width:
            yield bins


def cell_for_count(bins, count):
    """Return ``(index, bin)`` for the bin containing ``count``."""
    if type(count) is not int:
        raise ValueError("Count must be an integer")
    for index, bin_ in enumerate(bins):
        if bin_["lo"] <= count <= bin_["hi"]:
            return index, dict(bin_)
    raise ValueError(f"Count {count} is outside the partition range")


def bin_widths(bins):
    return [bin_["hi"] - bin_["lo"] for bin_ in bins]


def _member_mask(universe_index, members):
    mask = 0
    for household in members:
        mask |= 1 << universe_index[household]
    return mask


def check_transcript(universe, constraints):
    """Deduce what an outsider can infer from the posted ranges.

    ``constraints`` is a list of ``(members, lo, hi)`` count intervals.  The
    result records, for every household in ``universe``, whether the feasible
    assignments contain both ``active`` and ``suspended`` values.  A transcript
    is private exactly when the constraints are consistent and every household
    remains explainable in either state.
    """
    universe = [normalize_id(h, "household") for h in universe]
    index = {household: i for i, household in enumerate(universe)}
    if len(index) != len(universe):
        raise ValueError("Batch universe contains duplicate households")
    parsed = []
    for constraint in constraints:
        members, lo, hi = constraint
        members = normalize_members(members)
        unknown = [h for h in members if h not in index]
        if unknown:
            raise ValueError(f"Roster households outside batch universe: {unknown}")
        if type(lo) is not int or type(hi) is not int or lo < 0 or hi < lo:
            raise ValueError("Range endpoints must be non-negative integers with lo <= hi")
        parsed.append((_member_mask(index, members), lo, hi))

    values = {household: set() for household in universe}
    feasible = 0
    for assignment in range(1 << len(universe)):
        for member_mask, lo, hi in parsed:
            count = (assignment & member_mask).bit_count()
            if not lo <= count <= hi:
                break
        else:
            feasible += 1
            for i, household in enumerate(universe):
                values[household].add((assignment >> i) & 1)

    households = {}
    leaks = []
    for household in universe:
        seen = values[household]
        can_active = 0 in seen
        can_suspended = 1 in seen
        households[household] = {"active": can_active, "suspended": can_suspended}
        if not (can_active and can_suspended):
            leaks.append(household)
    return {
        "consistent": feasible > 0,
        "private": feasible > 0 and not leaks,
        "feasible_assignments": feasible,
        "households": households,
        "leaks": leaks,
    }


def truth_map(conclusions):
    """Convert ``{household: status}`` (or a list of review rows) to bool map."""
    if isinstance(conclusions, dict):
        return {normalize_id(h): normalize_status(s) == SUSPENDED
                for h, s in conclusions.items()}
    if isinstance(conclusions, list):
        result = {}
        for row in conclusions:
            if not isinstance(row, dict):
                raise ValueError("Conclusion rows must be objects")
            household = row.get("household") or row.get("id") or row.get("family")
            status = row.get("conclusion") or row.get("status") or row.get("result") \
                or row.get("decision") or row.get("outcome")
            result[normalize_id(household)] = normalize_status(status) == SUSPENDED
        return result
    raise ValueError("truth must be a mapping or a list of conclusion rows")


def group_count(members, suspended):
    return sum(1 for household in members if suspended.get(household, False))


def posted_constraints(universe, rosters, partitions, suspended):
    """Concrete ``(members, lo, hi)`` constraints for the sealed outcome."""
    constraints = []
    posted = {}
    for group_id, members in rosters.items():
        count = group_count(members, suspended)
        _, bin_ = cell_for_count(partitions[group_id], count)
        constraints.append((members, bin_["lo"], bin_["hi"]))
        posted[group_id] = {"count": count, "range": [bin_["lo"], bin_["hi"]]}
    return constraints, posted


def scheme_universal_check(universe, rosters, partitions, fixed=()):
    """Check a complete partition scheme for every possible suspension set.

    ``fixed`` holds already-public concrete ranges as ``(members, lo, hi)``;
    their intervals stay constant while the new grids are evaluated across all
    possible truths.  Returns ``(ok, witness)`` where ``witness`` describes
    the first outcome that breaks a household's two-state ambiguity.
    """
    universe = [normalize_id(h, "household") for h in universe]
    for mask in range(1 << len(universe)):
        suspended = {h: bool((mask >> i) & 1) for i, h in enumerate(universe)}
        constraints = list(fixed)
        for group_id, members in rosters.items():
            count = group_count(members, suspended)
            _, bin_ = cell_for_count(partitions[group_id], count)
            constraints.append((members, bin_["lo"], bin_["hi"]))
        check = check_transcript(universe, constraints)
        if not check["private"]:
            truth = {h: (SUSPENDED if suspended[h] else ACTIVE) for h in universe}
            return False, {"truth": truth, "check": check}
    return True, None


def _signature(partitions, group_order):
    return "|".join(
        ",".join(f"{b['lo']}-{b['hi']}" for b in partitions[g]) for g in group_order
    )


def pareto_front(schemes, vector_key="widths"):
    """Return schemes not strictly dominated on the named numeric vector."""
    front = []
    for candidate in schemes:
        vector = candidate[vector_key]
        dominated = False
        for other in schemes:
            other_vector = other[vector_key]
            keys = list(vector)
            if all(other_vector[g] <= vector[g] for g in keys) and \
                    any(other_vector[g] < vector[g] for g in keys):
                dominated = True
                break
        if not dominated:
            front.append(candidate)
    return front


def search_schemes(universe, groups, *, truth=None, fixed=(), privacy=PRIVACY_SCHEME,
                   pool_caps=True):
    """Enumerate every safe partition combination for the requested groups.

    Each group spec is a dict with ``group_id``, ``members`` and optional
    ``max_width`` (the shift's acceptable widest-bin width, also used to score
    excess) or explicit ``bins``.  When ``pool_caps`` is true the partition
    pool is restricted to ``max_width``; conflict resolution sets it false so
    that wider relaxation schemes can be enumerated.  ``fixed`` are
    already-public concrete range constraints.

    ``privacy="scheme"`` requires universal two-state ambiguity for every
    possible batch outcome; ``privacy="transcript"`` requires it only for the
    sealed ``truth``.
    """
    if privacy not in {PRIVACY_SCHEME, PRIVACY_TRANSCRIPT}:
        raise ValueError(f"Unknown privacy mode: {privacy}")
    specs = []
    group_order = []
    rosters = {}
    asks = {}
    pools = {}
    for raw in groups:
        if not isinstance(raw, dict):
            raise ValueError("Each group must be an object")
        group_id = normalize_id(raw.get("group_id") or raw.get("id") or raw.get("name"),
                                "group id")
        if group_id in rosters:
            raise ValueError(f"Duplicate group in this round: {group_id}")
        members = normalize_members(raw.get("members"))
        unknown = [h for h in members if h not in set(universe)]
        if unknown:
            raise ValueError(f"Group {group_id} has households outside the batch: {unknown}")
        ask = raw.get("max_width", raw.get("width_limit", raw.get("acceptable_width")))
        if ask is not None:
            ask = _nonneg_int(ask, "max_width")
        explicit = raw.get("bins", raw.get("partition"))
        if explicit is not None:
            bins = canonical_bins(len(members), explicit)
            if ask is not None and partition_max_width(bins) > ask:
                raise ValueError(f"Group {group_id} explicit bins exceed its width limit")
            pool = [bins]
        elif pool_caps:
            pool = list(iter_partitions(len(members), ask))
        else:
            pool = list(iter_partitions(len(members), None))
        specs.append(raw)
        group_order.append(group_id)
        rosters[group_id] = members
        asks[group_id] = ask
        pools[group_id] = pool

    suspended = truth_map(truth) if truth is not None else None
    safe = []

    def evaluate(choice):
        partitions = {g: choice[g] for g in group_order}
        universal_ok, witness = scheme_universal_check(universe, rosters, partitions, fixed)
        actual = None
        actual_ok = True
        posted = {}
        if suspended is not None:
            constraints, posted = posted_constraints(universe, rosters, partitions, suspended)
            all_constraints = list(fixed) + constraints
            actual = check_transcript(universe, all_constraints)
            actual_ok = actual["private"]
        if privacy == PRIVACY_SCHEME:
            accepted = universal_ok
        else:
            if suspended is None:
                raise ValueError("transcript privacy mode requires sealed conclusions")
            accepted = actual_ok
        if not accepted:
            return
        widths = {g: partition_max_width(partitions[g]) for g in group_order}
        excess = {g: max(0, widths[g] - asks[g]) if asks[g] is not None else 0
                  for g in group_order}
        safe.append({
            "partitions": {g: [dict(b) for b in partitions[g]] for g in group_order},
            "widths": widths,
            "excess": excess,
            "posted": posted,
            "privacy": actual,
            "universal_ok": universal_ok,
            "universal_witness": witness,
            "signature": _signature(partitions, group_order),
        })

    def recurse(index, choice):
        if index == len(group_order):
            evaluate(choice)
            return
        group_id = group_order[index]
        for bins in pools[group_id]:
            choice[group_id] = bins
            recurse(index + 1, choice)

    recurse(0, {})
    return safe, group_order, asks, rosters


def _nonneg_int(value, field):
    if type(value) is not int or value < 0:
        raise ValueError(f"{field} must be a non-negative integer")
    return value


def _selection_key(scheme, group_order, protect, mode):
    widths = scheme["widths"]
    excess = scheme["excess"]
    if mode == "priority" and protect is not None:
        return (excess[protect], widths[protect],
                max(excess.values()) if excess else 0,
                sum(excess[g] for g in group_order),
                tuple(excess[g] for g in group_order),
                sum(widths[g] for g in group_order),
                tuple(widths[g] for g in group_order), scheme["signature"])
    return (max(excess[g] for g in group_order) if group_order else 0,
            sum(excess[g] for g in group_order),
            tuple(excess[g] for g in group_order),
            sum(widths[g] for g in group_order),
            tuple(widths[g] for g in group_order), scheme["signature"])


def resolve_plan(universe, groups, *, truth=None, fixed=(), privacy=PRIVACY_SCHEME,
                 protect=None):
    """Choose the formal partition set for a reporting round.

    Returns a diagnosis dict with every safe Pareto frontier scheme and the
    counter-selected scheme.  When all requested width caps are satisfiable
    the precision-minimal Pareto scheme inside the caps is chosen; otherwise
    the round is a conflict and ``protect`` names the group whose precision the
    counter preserves (default: balanced minimax excess).  The returned
    ``width_report`` tells each shift the widest bin it actually gets and how
    many households that exceeds its ask by.
    """
    safe, group_order, asks, rosters = search_schemes(
        universe, groups, truth=truth, fixed=fixed, privacy=privacy, pool_caps=True)
    if protect is not None and protect not in {
            normalize_id(g.get("group_id") or g.get("id") or g.get("name"), "group id")
            for g in groups}:
        raise ValueError(f"protect group {protect!r} is not part of this round")

    demand_schemes = [s for s in safe
                      if all(asks[g] is None or s["widths"][g] <= asks[g]
                              for g in group_order)]
    conflict = not demand_schemes
    all_safe = safe
    if conflict:
        # The requested caps cannot be met jointly: enumerate relaxed grids so
        # the counter can choose which side's precision to preserve.
        all_safe, _, _, _ = search_schemes(
            universe, groups, truth=truth, fixed=fixed, privacy=privacy, pool_caps=False)

    if not all_safe:
        return {
            "feasible": False,
            "demand_feasible": False,
            "conflict": True,
            "privacy_mode": privacy,
            "group_order": group_order,
            "frontier": [],
            "selected": None,
            "width_report": {},
            "message": "No partition satisfies the joint privacy requirement",
        }

    if not conflict:
        frontier = pareto_front(demand_schemes, "widths")
        selected = min(frontier, key=lambda s: (
            sum(s["widths"][g] for g in group_order),
            tuple(s["widths"][g] for g in group_order), s["signature"]))
        selection = "within_requested_widths"
        frontier_view = pareto_front(demand_schemes, "widths")
    else:
        frontier = pareto_front(all_safe, "excess")
        selected = min(frontier, key=lambda s: _selection_key(
            s, group_order, protect, "priority" if protect else "balanced"))
        selection = "counter_priority" if protect else "balanced_conflict"
        frontier_view = frontier

    width_report = {}
    for g in group_order:
        widest = selected["widths"][g]
        asked = asks[g]
        width_report[g] = {
            "requested_width": asked,
            "widest_width": widest,
            "excess_households": max(0, widest - asked) if asked is not None else 0,
            "bins": selected["partitions"][g],
        }
    return {
        "feasible": True,
        "demand_feasible": not conflict,
        "conflict": conflict,
        "selection": selection,
        "protect": protect,
        "privacy_mode": privacy,
        "group_order": group_order,
        "rosters": rosters,
        "frontier": [_scheme_summary(s, group_order) for s in frontier_view],
        "candidate_count": len(all_safe),
        "selected": _scheme_summary(selected, group_order),
        "width_report": width_report,
    }


def _scheme_summary(scheme, group_order):
    return {
        "signature": scheme["signature"],
        "partitions": scheme["partitions"],
        "widths": scheme["widths"],
        "excess": scheme["excess"],
        "posted": scheme["posted"],
        "privacy": scheme["privacy"],
        "universal_ok": scheme["universal_ok"],
    }


def narrowest_width(universe, groups, ask_group, *, truth=None, fixed=(),
                    privacy=PRIVACY_SCHEME):
    """Answer a trial turn: the narrowest max width ``ask_group`` can report.

    The other groups keep their reported caps (``max_width`` in ``groups``).
    Searches widths from zero upward and returns the first achievable one with
    a concrete achieving scheme.
    """
    if ask_group not in {normalize_id(g.get("group_id") or g.get("id") or g.get("name"),
                                      "group id") for g in groups}:
        raise ValueError(f"Trial asks about unknown group {ask_group!r}")
    target_members = next(normalize_members(g["members"]) for g in groups
                          if normalize_id(g.get("group_id") or g.get("id") or g.get("name"),
                                          "group id") == ask_group)
    target_size = len(target_members)
    base = []
    for g in groups:
        item = dict(g)
        gid = normalize_id(g.get("group_id") or g.get("id") or g.get("name"), "group id")
        if gid == ask_group:
            item.pop("max_width", None)
            item.pop("width_limit", None)
            item.pop("acceptable_width", None)
        base.append(item)
    last_diagnosis = None
    for width in range(target_size + 1):
        trial_groups = [dict(g) for g in base]
        for g in trial_groups:
            gid = normalize_id(g.get("group_id") or g.get("id") or g.get("name"), "group id")
            if gid == ask_group:
                g["max_width"] = width
        diagnosis = resolve_plan(universe, trial_groups, truth=truth, fixed=fixed,
                                 privacy=privacy)
        last_diagnosis = diagnosis
        if diagnosis["feasible"] and diagnosis["demand_feasible"]:
            selected = diagnosis["selected"]
            return {
                "ask_group": ask_group,
                "narrowest_width": width,
                "achievable": True,
                "partition": selected["partitions"][ask_group],
                "companion_widths": selected["widths"],
                "scheme": selected,
                "trial_groups": trial_groups,
            }
    return {
        "ask_group": ask_group,
        "narrowest_width": target_size,
        "achievable": False,
        "message": "No suitable partition within the negotiated caps",
        "diagnosis": last_diagnosis,
    }
