"""Non-mutating review cues and anchor-level role hints, never analysis observations."""
import re
from collections import Counter
from run_vl_tables import cell_map
from header_partitions import partition_alerts


def role_review(raw):
    result={'alerts':partition_alerts(raw),'row_roles':[],'expanded_cells_are_observations':False,
            'source_accuracy_verified':False,'analysis_ready':False}
    try:tables=cell_map(raw)
    except (ValueError,TypeError):return result
    for table in tables:
        byrow={}
        for c in table['cells']:byrow.setdefault(c['row'],[]).append(c)
        for ri,cs in byrow.items():
            text=' '.join(c['text'] for c in cs);first=cs[0]['text'].strip()
            key={'table_index':table['table_index'],'row':ri}
            kind=None
            if re.match(r'(?i)^(?:LSD|S[.]?E[.]?M|S[.]?E[.]?D|CV|P\s+(?:value|tillage|depth)|p[- ]?value|ANOVA|Pr\s*>|F[- ]?value)\b',first):kind='statistical_footer_candidate'
            elif re.match(r'(?i)^(?:mean|average|total|overall)\b',first):kind='summary_or_marginal_mean_candidate'
            elif len(cs)<=2 and any(c['colspan']>1 for c in cs) and not re.search(r'^\s*[+−-]?\d',first):kind='section_or_shared_context_candidate'
            if kind:result['row_roles'].append({**key,'role':kind,'source_literal':first,'confirmed':False,'do_not_duplicate_as_observations':True})
            letters=[c for c in cs[1:] if re.fullmatch(r'[a-zA-Z]{1,3}|ns|NS',c['text'].strip())]
            numbers=[c for c in cs[1:] if re.match(r'^\s*[+−-]?(?:\d|[.]\d)',c['text'].replace('$',''))]
            if len(letters)>=4 and len(numbers)>=2:
                result['alerts'].append({**key,'kind':'separate_value_and_statistical_letter_columns',
                    'letter_columns':[c['column'] for c in letters],'automatic_edit':False,'confirmed_error':False,
                    'requires_value_letter_group_and_parent_header_binding':True})
            if not first and len(numbers)>=3:
                result['alerts'].append({**key,'kind':'unlabeled_numeric_row_requires_wrapped_cell_or_row_scope_review',
                    'automatic_edit':False,'confirmed_error':False})
    return result
