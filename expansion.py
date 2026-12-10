"""Local, non-eligibility annotations for possible future outcome-scope expansion."""
from __future__ import annotations

RULE_VERSION = 'potential-expansion-v2.3.1'
FIELDS = ['potential_expansion', 'potential_expansion_label',
          'potential_expansion_stage', 'potential_expansion_reason_code',
          'potential_expansion_comparison_source', 'potential_expansion_note',
          'potential_expansion_rule']


def expansion_annotation(ta=None, ft=None):
    """Annotate the terminal exclusion; never alter a decision or route.

    The first-round rule reproduces the user-selected 54-record cohort exactly.
    Full-text E06 is the same outcome-only rule, using a recorded direct comparison.
    Other reason codes, missing/unclear comparisons and non-exclusions do not qualify.
    """
    ta, ft = ta or {}, ft or {}
    result = dict(zip(FIELDS, [False, '', '', '', '', '', RULE_VERSION]))
    if ta.get('decision') == 'exclude':
        decision, stage, code = ta, 'title_abstract', 'TA05'
    elif ft:
        decision, stage, code = ft, 'full_text', 'E06'
    else:
        return result
    if decision.get('decision') != 'exclude' or decision.get('primary_reason') != code:
        return result
    assessment = decision.get('initial_assessment') or {}
    direct = assessment.get('direct_comparison') if isinstance(assessment, dict) else None
    comparison_source = stage
    if stage == 'full_text' and direct is None:
        initial_assessment = ta.get('initial_assessment') or {}
        direct = (initial_assessment.get('direct_comparison')
                  if isinstance(initial_assessment, dict) else None)
        comparison_source = 'title_abstract'
    if direct != 'present':
        return result
    result.update(potential_expansion=True,
                  potential_expansion_label='潜在可拓展文章',
                  potential_expansion_stage=stage,
                  potential_expansion_reason_code=code,
                  potential_expansion_comparison_source=comparison_source,
                  potential_expansion_note='已识别直接管理比较，因本轮目标结局范围不符排除；扩展范围时复核。原排除结论保留，不自动纳入或提取。')
    return result
