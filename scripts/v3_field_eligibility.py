"""Separate unavailable descriptive fields from the eligibility of arm means.

This layer never approves the field value, modifies a source, or overrides a
validator error. Only named non-pairing fields are eligible for this routing.
Uncertain treatment identity, allocation, mean/n/depth/unit and formula evidence
remain governed by the original checks.
"""
from __future__ import annotations

import hashlib
import json
import re

from source_context_contract import FORMAT, evidence_quotes, normal
from v3_message_routing import observation_members, subject_id
from v3_treatment_identity import TillageIdentity

BASELINE_FIELDS = {"baseline_soc_value", "baseline_ph", "baseline_total_n",
                   "baseline_available_p_value", "baseline_available_k_value"}
SITE_FIELDS = BASELINE_FIELDS | {"latitude", "longitude"}
UNKNOWN = {"", "unknown", "unclear", "not_reported", "pending", "n/a", "na"}
DIRECT_METHODS = {"direct_table", "direct_text", "digitized_figure"}
BASELINE_MESSAGES = {"source-bound value/unit/timing evidence required; legacy value not approved",
                     "source review pending", "baseline timing must be established before core import",
                     "source-only decision needs reason"} | {
                     "missing " + key for key in ("source_pdf_page", "source_locator", "source_quote", "timing",
                                                 "depth_basis", "raw_value", "raw_unit", "disposition")}
FIELDS = ["restriction_id", "paper_id", "owner_table", "record_id", "experiment_id", "field",
          "raw_value", "field_status", "value_usable", "blocked_uses", "reason", "source_pages",
          "evidence_status", "observation_ids", "pair_ids", "message_ids", "dependency_blocked_observation_ids",
          "dependency_blocked_pair_ids"]


def read_object(path):
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def randomized_claim(text):
    for clause in re.split(r"[.;]", normal(text).lower()):
        if re.search(r"\brandomi[sz]ed(?:[- ]complete)?[- ]+blocks?\b", clause):
            if not re.search(r"\b(?:not|no|without|unknown|unclear|whether|if|could|might)\b|\bnon[- ]random", clause):
                return True
    return False


def manager_gap_only(record, experiment, folder, paper):
    if record.get("status") not in {"source_pending", "source_resolved_as_reported"} or not record.get("reviewer"):
        return False
    if normal(record.get("management_actor")).lower() not in UNKNOWN:
        return False
    if record.get("design") not in {"station_field_experiment", "farmer_managed_intervention", "other"}:
        return False
    if not randomized_claim(record.get("allocation", "")) or experiment.get("randomized") != "yes":
        return False
    unit = normal(experiment.get("experimental_unit")).lower()
    if unit in UNKNOWN or re.search(r"unknown|unclear|unreported|not (?:reported|specified|established)", unit):
        return False
    setting = normal(record.get("setting")).lower()
    places = list(re.finditer(r"\b(?:field experiment|research farm|experimental (?:farm|station))\b", setting))
    if not any(not re.search(r"\b(?:not|no|without|unknown|unclear|whether|if)\b", setting[max(0, m.start()-45):m.start()]) for m in places):
        return False
    if record.get("status") == "source_pending":
        reason = normal(record.get("reason")).lower()
        if not re.search(r"manager|person\(s\) managing|who carried out", reason):
            return False
        for clause in re.split(r"[.;]", reason):
            if re.search(r"\b(?:not|unknown|unclear|missing|unavailable|unreported)\b", clause):
                if not re.search(r"manager|person\(s\) managing|who carried out|supplementary management descriptions unavailable", clause):
                    return False
        # An actor gap cannot swallow an additional allocation or comparability gap.
        if re.search(r"confound|cointervention|imbalance|differ(?:s|ent|ence)?|yield|outcome|denominator|formula|"
                     r"(?:random\w*|allocation|treatments?|replication|operations?|rates?|units?|depth)\s+(?:is |are )?"
                     r"(?:unknown|unclear|missing|not (?:reported|specified|established))", reason):
            return False
    try:
        quotes = evidence_quotes(folder, record.get("evidence"), paper)
    except (OSError, ValueError, TypeError, KeyError):
        return False
    if any(re.search(r"\b(?:not|no|without|non)[- ]+(?:a )?random", q.lower()) for q in quotes):
        return False
    return any(randomized_claim(q) for q in quotes)


class FieldPolicy:
    def __init__(self, folder, data):
        self.folder, self.data = folder, data
        self.experiments = {r["experiment_id"]: r for r in data["experiments"]}
        self.arms = {r["arm_id"]: r for r in data["treatment_arms"]}
        self.context = read_object(folder / "source_context_evidence.json")
        self.manager_cache = {}
        self.tillage_identity = None

    def _make(self, table, rid, field, value, experiment_id="", pages=(), evidence_status="unresolved"):
        identity = [self.folder.name, table, rid, field]
        restriction_id = "FIELD_" + hashlib.sha256(json.dumps(identity, separators=(",", ":")).encode()).hexdigest()[:20]
        uses = ["covariate_analysis", "matching", "derived_values"]
        if field in {"latitude", "longitude"}:
            uses += ["geographic_linkage", "climate_lookup"]
        elif field == "arm_established_year":
            uses += ["adoption_duration_derivation"]
        elif field == "management_actor":
            uses = ["management_actor_classification", "management_actor_subgroup"]
        elif field == "soil_inversion":
            uses += ["inversion_classification", "inversion_subgroup", "tillage_intensity_derivation"]
        return {"restriction_id": restriction_id, "paper_id": self.folder.name, "owner_table": table,
                "record_id": rid, "experiment_id": experiment_id, "field": field, "raw_value": value,
                "field_status": "unavailable", "value_usable": False, "blocked_uses": uses,
                "reason": "field_unavailable:" + table + "." + field, "source_pages": sorted(set(map(str, pages))),
                "evidence_status": evidence_status}

    def classify(self, message):
        eid = subject_id(message, self.experiments)
        if eid and message.startswith("baseline " + eid + "."):
            field, _, body = message[len("baseline " + eid + "."):].partition(": ")
            if field in BASELINE_FIELDS and body in BASELINE_MESSAGES:
                return self._make("experiments", eid, field, self.experiments[eid].get(field, ""), eid)
        if eid and message.startswith("experiments." + eid + "."):
            field, _, body = message[len("experiments." + eid + "."):].partition(": ")
            if field in SITE_FIELDS and body in {"metadata has not been reviewed", "raw DMS coordinate anomaly remains unresolved"}:
                return self._make("experiments", eid, field, self.experiments[eid].get(field, ""), eid)
        aid = subject_id(message, self.arms)
        if aid and message == f"treatment_arms.{aid}.soil_inversion: metadata has not been reviewed":
            if self.tillage_identity is None:
                self.tillage_identity = TillageIdentity(self.folder, self.data, self.context)
            identity = self.tillage_identity.restriction_evidence(aid)
            if identity is not None:
                return self._make("treatment_arms", aid, "soil_inversion", self.arms[aid].get("soil_inversion", ""),
                                  self.arms[aid].get("experiment_id", ""), identity["source_pages"],
                                  "author_tillage_identity_supported_inversion_unverified")
        if aid and message == f"treatment_arms.{aid}.arm_established_year: metadata has not been reviewed":
            return self._make("treatment_arms", aid, "arm_established_year", self.arms[aid].get("arm_established_year", ""),
                              self.arms[aid].get("experiment_id", ""))
        match = re.fullmatch(r"baseline reconciliation (.+): auxiliary (\w+) needs explicit experiment/depth/timing disposition", message)
        if match and match[2] in BASELINE_FIELDS:
            rows = [r for r in self.data.get("context_table_text_values", []) if r.get("side_id") == match[1]]
            aliases = {"oc": "baseline_soc_value", "soc": "baseline_soc_value", "organic carbon": "baseline_soc_value", "ph": "baseline_ph"}
            if len(rows) == 1 and rows[0].get("category") == "baseline" and aliases.get(rows[0].get("column", "").strip().lower()) == match[2]:
                return self._make("context_table_text_values", match[1], match[2], rows[0].get("value_raw", ""),
                                  pages=[rows[0].get("page", "")])
        if eid and (message == eid + ": study design remains unclear" or message.startswith(eid + ": study_designs source pending: ")):
            if eid not in self.manager_cache:
                paper_rows = self.data.get("papers", [])
                paper = paper_rows[0] if len(paper_rows) == 1 else {}
                rows = self.context.get("study_designs", [])
                matches = [r for r in rows if isinstance(r, dict) and r.get("experiment_id") == eid] if isinstance(rows, list) else []
                valid = (self.context.get("format") == FORMAT and self.context.get("paper_id") == paper.get("paper_id")
                         and len(matches) == 1 and manager_gap_only(matches[0], self.experiments[eid], self.folder, paper))
                self.manager_cache[eid] = matches[0] if valid else None
            record = self.manager_cache[eid]
            if record is not None:
                expected = (eid + ": study_designs source pending: " + record.get("reason", "")
                            if record["status"] == "source_pending" else eid + ": study design remains unclear")
                if message == expected:
                    return self._make("study_designs", eid, "management_actor", record.get("management_actor", ""), eid,
                                      [e["physical_page"] for e in record["evidence"]], "randomized_design_source_bound_actor_unreported")
        return None

    def targets(self, restriction):
        table, rid = restriction["owner_table"], restriction["record_id"]
        return [r["arm_observation_id"] for r in self.data["arm_observations"]
                if (table == "context_table_text_values"
                    or (table in {"experiments", "study_designs"} and r.get("experiment_id") == rid)
                    or (table == "treatment_arms" and rid in observation_members(r, self.data)))]

    def dependencies(self, restriction, observation_ids):
        if restriction["field"] == "management_actor":
            return []
        if restriction["field"] == "soil_inversion":
            return [r["arm_observation_id"] for r in self.data["arm_observations"]
                    if r["arm_observation_id"] in observation_ids and not self.identity_independent_mean(r)]
        # Only independently reported means may be released from a covariate
        # hold. Unknown/derived extraction still needs an input-dependency audit.
        return [r["arm_observation_id"] for r in self.data["arm_observations"]
                if r["arm_observation_id"] in observation_ids and
                (r.get("extraction_method") not in DIRECT_METHODS or
                 re.search(r"(?:calculat|deriv|convert)\w*.{0,100}(?:baseline|initial|pre[- ]treatment)",
                           r.get("extraction_notes", ""), re.I))]

    def pair_dependency(self, restriction, pair):
        if restriction["field"] != "soil_inversion":
            return False
        ids = {pair["treatment_obs_id"], pair["control_obs_id"]}
        rows = [r for r in self.data["arm_observations"] if r["arm_observation_id"] in ids]
        return len(rows) != 2 or not all(self.identity_independent_mean(r) for r in rows)

    def identity_independent_mean(self, row):
        # An author-defined treatment cannot certify a mean derived using an
        # unavailable inversion/intensity attribute or an unknown input chain.
        return (row.get("extraction_method") in DIRECT_METHODS
                and not re.search(r"(?:calculat|deriv|convert)\w*.{0,100}(?:soil[- _]?inversion|tillage intensity)",
                                  row.get("extraction_notes", ""), re.I)
                and self.tillage_identity.observation(row))

    def identity_audit(self):
        return self.tillage_identity.audit() if self.tillage_identity is not None else {"arms": [], "periods": []}
