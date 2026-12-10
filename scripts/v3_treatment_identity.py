"""Author-defined tillage identity without inferring the soil-inversion attribute."""
from __future__ import annotations

import json
import re

from management_contract import FORMAT as MANAGEMENT_FORMAT, _period
from source_context_contract import contains_token, evidence_quotes, normal, validate_source_context
from v3_message_routing import observation_members

PATTERNS = {"CT": r"\bconventional[- ]till(?:age)?\b", "NT": r"\b(?:no|zero)[- ]till(?:age)?\b"}
UNKNOWN_INVERSION = {"", "unclear", "unknown", "not_reported"}


def described_category(text):
    text = normal(text).lower()
    found = {cat for cat, pattern in PATTERNS.items() if re.search(pattern, text)}
    return next(iter(found)) if len(found) == 1 else ""


def uncertain_identity(text, name):
    """Reject explicit negation/uncertainty around an otherwise matched label."""
    if not name:
        return False
    for match in re.finditer(r"(?<!\w)" + re.escape(name) + r"(?!\w)", text, re.I):
        before = re.split(r"[.;]", text[max(0, match.start()-45):match.start()])[-1]
        after = text[match.end():match.end()+80]
        if (re.search(r"\b(?:not|unknown|unclear|whether)\b.{0,35}$", before, re.I)
                or re.match(r"\s+(?:(?:was|were|is|are|status|identity|classification|use)\s+)*"
                            r"(?:not|unknown|unclear|uncertain)\b", after, re.I)):
            return True
    return False


class TillageIdentity:
    def __init__(self, folder, data, context):
        self.folder, self.data, self.context = folder, data, context
        self.arms = {r["arm_id"]: r for r in data["treatment_arms"]}
        papers = data.get("papers", [])
        self.paper = papers[0] if len(papers) == 1 else {}
        self.names = set(validate_source_context(folder, data)["names_reviewed"])
        if len(self.arms) != len(data["treatment_arms"]) or len(papers) != 1:
            self.names.clear()
        try:
            obj = json.loads((folder / "management_evidence.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            obj = {}
        self.management_valid = (isinstance(obj, dict) and obj.get("format") == MANAGEMENT_FORMAT
                                 and obj.get("semantic_contract_version") == 1 and obj.get("paper_id") == self.paper.get("paper_id")
                                 and obj.get("coverage_status") in {"complete", "source_pending"})
        self.arm_cache, self.period_cache, self.quote_cache = {}, {}, {}

    def quotes(self, evidence):
        key = json.dumps(evidence, sort_keys=True)
        if key not in self.quote_cache:
            try:
                self.quote_cache[key] = evidence_quotes(self.folder, evidence, self.paper)
            except (OSError, ValueError, KeyError, TypeError):
                self.quote_cache[key] = []
        return self.quote_cache[key]

    def arm(self, aid):
        if aid in self.arm_cache:
            return self.arm_cache[aid]
        arm = self.arms.get(aid, {})
        category, name = arm.get("tillage_category", ""), normal(arm.get("tillage_name_reported"))
        records = self.context.get("arm_names", [])
        matched = [r for r in records if isinstance(r, dict) and r.get("arm_id") == aid] if isinstance(records, list) else []
        record = matched[0] if len(matched) == 1 else {}
        evidence = record.get("evidence")
        evidence = evidence if isinstance(evidence, list) else []
        quotes = self.quotes(evidence) if aid in self.names else []
        supported = (aid in self.names and category in PATTERNS and described_category(name) == category
                     and any(contains_token(q, name) for q in quotes))
        if record.get("status") == "source_components":
            components = record.get("components")
            components = [c for c in components if isinstance(c, dict) and normal(c.get("role")).lower() == "tillage"] if isinstance(components, list) else []
            supported = supported and len(components) == 1 and components[0].get("reported_token") == category
            supported = supported and bool(re.search(r"\(" + re.escape(category) + r"\)", name))
        else:
            label = normal(record.get("reported_name"))
            adjacent = re.escape(label) + r"\s*(?:[:=–—-]\s*)?" + re.escape(name)
            supported = supported and bool(label) and (label.casefold() == name.casefold()
                or any(re.search(adjacent, q, re.I) for q in quotes)
                or (label == category and bool(re.search(r"\(" + re.escape(category) + r"\)", name))))
        if category == "NT" and normal(arm.get("soil_inversion")).lower() == "yes":
            supported = False
        # A term appearing in a negated/uncertain statement is not affirmative identity evidence.
        if any(uncertain_identity(q, name) for q in quotes):
            supported = False
        result = {"arm_id": aid, "tillage_category": category, "tillage_name_reported": name,
                  "identity_supported": bool(supported), "soil_inversion_certified": False,
                  "source_pages": sorted({str(e["physical_page"]) for e in evidence if isinstance(e, dict) and "physical_page" in e}),
                  "reason": "source_bound_author_tillage_name" if supported else "tillage_name_or_binding_unresolved"}
        self.arm_cache[aid] = result
        return result

    def restriction_evidence(self, aid):
        arm = self.arms.get(aid, {})
        rows = [r for r in self.data.get("metadata_evidence", []) if
                (r.get("table"), r.get("record_id"), r.get("field")) == ("treatment_arms", aid, "soil_inversion")]
        if (normal(arm.get("soil_inversion")).lower() not in UNKNOWN_INVERSION or len(rows) != 1
                or rows[0].get("normalized_value", "") != arm.get("soil_inversion", "")
                or rows[0].get("review_status") not in {"unresolved", "pending", "not_reviewed"}):
            return None
        identity = self.arm(aid)
        return identity if identity["identity_supported"] else None

    def period(self, aid, period):
        key = (aid, period)
        if key in self.period_cache:
            return self.period_cache[key]["identity_supported"]
        identity = self.arm(aid)
        rows = [r for r in self.data.get("management_records") or [] if isinstance(r, dict)
                and r.get("arm_id") == aid and r.get("dimension") == "tillage_operations" and _period(r) == period]
        record = rows[0] if len(rows) == 1 else {}
        source = record.get("source", {})
        quotes = self.quotes([source]) if isinstance(source, dict) else []
        category = identity["tillage_category"]
        value = normal(record.get("value_reported"))
        value_category = described_category(value)
        opposite = "CT" if category == "NT" else "NT"
        supported = (identity["identity_supported"] and self.management_valid and len(rows) == 1
                     and record.get("status") == "reported" and bool(quotes)
                     and (value_category == category or (not value_category and contains_token(value, category)))
                     and not contains_token(value, opposite))
        if value_category and value_category != category:
            supported = False
        if supported:
            # Category code must remain tied to an author-defined arm in the source.
            labels = [category, self.arms[aid].get("arm_label_reported", ""), identity["tillage_name_reported"]]
            if not any(contains_token(q, label) for q in quotes for label in labels if label):
                supported = False
            if any(uncertain_identity(q, label) for q in [value, *quotes] for label in labels if label):
                supported = False
            if category == "NT":
                for q in [value, *quotes]:
                    for clause in re.split(r"[.;]", q):
                        if any(contains_token(clause, label) for label in labels if label):
                            for operation in re.finditer(r"\b(?:ploughed|plowed|rotovated|inverted|conventionally tilled)\b", clause, re.I):
                                # Negating one operation must not mask another
                                # affirmative operation in the same clause.
                                before = clause[:operation.start()]
                                if not re.search(r"\b(?:not|without|no)\s+(?:soil\s+)?$", before, re.I):
                                    supported = False
        self.period_cache[key] = {"arm_id": aid, "period": list(period), "identity_supported": bool(supported),
                                  "source_page": source.get("physical_page", "") if isinstance(source, dict) else "",
                                  "reason": "source_bound_tillage_period" if supported else "tillage_period_missing_pending_or_conflicting"}
        return bool(supported)

    def observation(self, row):
        members = observation_members(row, self.data)
        # A marginal mean needs explicit identity for every member, not just one.
        return bool(members) and all(self.period(a, _period(row)) for a in sorted(members))

    def audit(self):
        return {"arms": list(self.arm_cache.values()), "periods": list(self.period_cache.values()),
                "source_accuracy_verified": False, "soil_inversion_certified": False}
