"""Route full-validator messages without weakening or altering the validator.

Mapping decisions and explicit unknown source context are retained as holds.
They are not repeatedly sent to an extractor with identical source material.
This is scheduling, never a scientific approval or a source-conflict verdict.
"""
from __future__ import annotations
import re

def route_blocker(message):
    text=str(message)
    if re.fullmatch(r'A\d{4}[-_][A-Za-z0-9_-]+: outcome candidate requires ontology review; reported definition remains preserved',text):
        return 'ontology_review_hold'
    if re.fullmatch(r'A\d{4}[-_][A-Za-z0-9_-]+: outcome metric differs from ontology and requires a reviewed mapping decision',text):
        return 'ontology_review_hold'
    if re.match(r'^management A\d{4}[-_][^:]+: source_pending: ',text):
        return 'source_context_hold'
    if text=='management observation year is unspecified; exact temporal coverage remains source pending':
        return 'source_context_hold'
    if re.fullmatch(r'result A\d{4}[-_][A-Za-z0-9_-]+: time_basis identity is explicitly unknown; retain the source limitation, do not fill it by inference',text):
        return 'source_context_hold'
    return 'actionable_extraction'

def route_report(report):
    buckets={'actionable_errors':list(report.get('errors',[])),
             'actionable_extraction':[],'ontology_review_hold':[],'source_context_hold':[]}
    for message in report.get('blockers',[]):buckets[route_blocker(message)].append(message)
    return {'queues':buckets,'counts':{k:len(v) for k,v in buckets.items()},
            'full_errors_unchanged':len(report.get('errors',[])),
            'full_blockers_unchanged':len(report.get('blockers',[])),
            'extraction_complete':report.get('extraction_complete',False),
            'source_accuracy_verified':False,'analysis_ready':False,
            'boundary':'Deferred messages are still unresolved. Routing is not proof of a source conflict, correctness, completeness, or analysis readiness.'}
