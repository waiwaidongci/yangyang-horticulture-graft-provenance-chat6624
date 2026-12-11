"""Use structured domain evidence and preserve exact quoted provenance."""
from . import releases


def common_record(raw, required):
    releases.fields(raw, ("heading", "quotation", *required))
    return {"heading": releases.text(raw["heading"], 150), "quotation": releases.text(raw["quotation"], 1800)}


def common_query(raw, required):
    releases.fields(raw, ("words", *required))
    value = raw["words"]
    if not isinstance(value, str) or len(value) > 160:
        raise ValueError("words must be a string up to 160 characters")
    return {"words": releases.text(value, 160) if value.strip() else ""}


def choice(raw, choices):
    if raw not in choices:
        raise ValueError("Unknown value. Expected one of " + ", ".join(choices))
    return raw


def keys(raw, parser=releases.key, minimum=1, maximum=20):
    if not isinstance(raw, list) or not minimum <= len(raw) <= maximum:
        raise ValueError(f"Use between {minimum} and {maximum} list entries")
    normalized = [parser(item) for item in raw]
    if len(set(normalized)) != len(normalized):
        raise ValueError("Duplicate list entry")
    return sorted(normalized)


def interval(raw, low=0, high=3600):
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError("Use a two-endpoint interval")
    left = releases.integer(raw[0], low, high - 1)
    return [left, releases.integer(raw[1], left + 1, high)]


def result(status, issuable, **details):
    return {"state": status, "issuable": issuable} | details


def unverified():
    return result("evidence_unavailable", False), []


def compile_answer(query, ranked, reader, channel, hidden, clock):
    decision, citations = decide(query, ranked, reader, channel, hidden, clock)
    eligible = {row["document"]: row for _, row in ranked}
    distinct = {row["document"]: row for row in citations}
    if any(eligible.get(name) != row for name, row in distinct.items()):
        raise RuntimeError("Citation must come from the visible evidence set")
    if len(distinct) > 64:
        return result("refinement_required", False), []
    if decision["issuable"] and not distinct:
        raise RuntimeError("An issuable decision requires at least one citation")
    return decision, list(distinct.values())


def union_spans(spans):
    """Coalesce ordered, half-open intervals for observed coverage and gap checks."""
    merged = []
    for left, right in sorted(spans):
        if merged and left <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], right)
        else:
            merged.append([left, right])
    return merged


def span_length(spans):
    return sum(right - left for left, right in spans)


def intersection(first, second):
    left, right = max(first[0], second[0]), min(first[1], second[1])
    return [left, right] if left < right else None


def diagnosis(metric, expected, observed, checks):
    return {"metric": metric, "expected": expected, "observed": observed,
            "failed": [name for name, valid in checks if not valid],
            "violation_count": sum(not valid for _, valid in checks)}

CHANNELS = ("transfer-desk", "receiving-nursery")
KINDS = ("origin", "graft-link", "transfer-consent")


def validate(raw):
    base = common_record(raw, ("nursery", "cultivar", "ledger", "kind", "details"))
    kind, details = choice(raw["kind"], KINDS), raw["details"]
    if kind == "graft-link":
        releases.fields(details, ("unit", "scion_parent", "rootstock", "operation"))
    elif kind == "origin":
        releases.fields(details, ("unit", "source_kind"))
    else:
        releases.fields(details, ("unit", "recipient", "sites", "days"))
    value = {key: releases.key(val) for key, val in details.items() if key not in {"sites", "days"}}
    if kind == "transfer-consent":
        value |= {"sites": keys(details["sites"]), "days": interval(details["days"], 1, 367)}
    if kind == "origin":
        value["source_kind"] = choice(value["source_kind"], ("mother-stock", "rootstock-lot"))
    return base | {name: releases.key(raw[name]) for name in ("nursery", "cultivar", "ledger")} | {"kind": kind, "details": value}


def query(raw):
    base = common_query(raw, ("nursery", "cultivar", "ledger", "unit", "recipient", "site", "day"))
    return base | {name: releases.key(raw[name]) for name in ("nursery", "cultivar", "ledger", "unit", "recipient", "site")} | {
        "day": releases.integer(raw["day"], 1, 366)}


def search_fields(record):
    fields = [item for item in record["details"].values() if isinstance(item, str)]
    return [(record["nursery"], 4), (record["cultivar"], 6), (record["ledger"], 3), (" ".join(fields), 4)]


def relevance(question, row, clock):
    if any(question[name] != row[name] for name in ("nursery", "cultivar", "ledger")):
        return None
    return 15 if row["details"]["unit"] == question["unit"] else 5


def narrow(scored):
    heads = {row["payload"]["details"]["unit"] for score, row in scored if score == 15}
    selected = set(heads)
    previous = set()
    links = [row["payload"]["details"] for _, row in scored if row["payload"]["kind"] == "graft-link"]
    while selected != previous:
        previous = set(selected)
        for link in links:
            if link["unit"] in selected:
                selected.update((link["scion_parent"], link["rootstock"]))
    return [(score, row) for score, row in scored if row["payload"]["details"]["unit"] in selected]


def _walk(head, links, origins):
    chain, rootstocks, failures = [], set(), set()
    unit = head
    while unit not in chain:
        chain.append(unit)
        if unit in origins.get("mother-stock", set()) and unit not in links:
            return chain, rootstocks, sorted(failures)
        variants = links.get(unit, [])
        if len(variants) != 1:
            failures.add("missing-scion-source" if not variants else "conflicting-parent")
            return chain, rootstocks, sorted(failures)
        parent = variants[0]
        rootstocks.add(parent["rootstock"])
        unit = parent["scion_parent"]
    failures.add("cyclic-scion-lineage")
    return chain, rootstocks, sorted(failures)


def decide(question, ranked, reader, channel, hidden, clock):
    if hidden or channel not in CHANNELS or not ranked:
        return unverified()
    links, origins, authorizations = {}, {}, []
    for _, row in ranked:
        detail = row["payload"]["details"]
        kind = row["payload"]["kind"]
        if kind == "graft-link":
            links.setdefault(detail["unit"], []).append(detail)
        elif kind == "origin":
            origins.setdefault(detail["source_kind"], set()).add(detail["unit"])
        elif detail["unit"] == question["unit"] and detail["recipient"] == question["recipient"]:
            authorizations.append(row)
    chain, roots, chain_failures = _walk(question["unit"], links, origins)
    missing = sorted(roots - origins.get("rootstock-lot", set()))
    active = [row for row in authorizations if question["site"] in row["payload"]["details"]["sites"]
              and row["payload"]["details"]["days"][0] <= question["day"] < row["payload"]["details"]["days"][1]]
    metrics = diagnosis("graft-custody-and-consent", {"blocked_lineage_edges": 0, "unverified_rootstocks": 0, "minimum_active_consents": 1},
        {"scion_hops": len(chain)-1, "lineage_problems": chain_failures, "missing_rootstocks": missing, "active_consents": len(active)}, [
            ("scion_lineage", not chain_failures), ("rootstock_sources", bool(roots) and not missing), ("receiving_consent", bool(active)),
        ])
    provenance = [row for _, row in ranked if row["payload"]["kind"] != "transfer-consent"]
    cited = provenance + active
    if metrics["failed"]:
        return result("transfer_provenance_hold", False, diagnostic=metrics), cited
    return result("graft_transfer_evidence_ready", True, unit=question["unit"], recipient=question["recipient"],
                  scion_lineage=chain, rootstocks=sorted(roots), diagnostic=metrics), cited
