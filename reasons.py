"""Stage-local reason vocabulary. Aliases change labels, not scientific criteria."""
TA_REASONS = {
    'TA01': '主题明显与农田保护性农业无关', 'TA02': '明确非农田作物系统',
    'TA03': '耕作、残茬、轮作三组件完全不涉及', 'TA04': '明确无比较组（不用于survey或mixed）',
    'TA05': '明确无任何目标结局', 'TA06': '明确非原始研究，如纯综述、汇总他人研究',
    'TA07': '仅非田间环境或模型（不用于survey或mixed）', 'TA08': '明确不合格出版类型，如书评、图书通告',
}
FT_REASONS = {
    'E01': '非田间处理环境（不用于survey或mixed）', 'E02': '明确无合格CT对照（不用于survey或mixed）',
    'E04': '仅模型研究，无合格田间或survey部分', 'E05': '耕作、残茬、轮作三组件完全不涉及',
    'E06': '全文明确无任何目标结局', 'E12': '仅独立室内处理，无可归属田间处理的结果（不用于survey或mixed）',
    'E13': '明确不合格出版类型，如书评、图书通告', 'E15': '主题明显与农田保护性农业无关',
    'E16': '明确非农田作物系统', 'E17': '明确无比较组（不用于survey或mixed）',
    'E18': '明确非原始研究，如纯综述、汇总他人研究；原始survey不是综述',
}
DEFER = {'E03', 'E07', 'E08', 'E09', 'E10', 'E11', 'E14'}
EQUIVALENT = {'TA01': 'E15', 'TA02': 'E16', 'TA03': 'E05', 'TA04': 'E17',
              'TA05': 'E06', 'TA06': 'E18', 'TA08': 'E13'}


def normalize_reason(code, stage):
    allowed = TA_REASONS if stage == 'title_abstract' else FT_REASONS
    mapping = {v: k for k, v in EQUIVALENT.items()} if stage == 'title_abstract' else EQUIVALENT
    normalized = mapping.get(code, code) if code not in allowed else code
    return normalized, normalized in allowed


def stage_instruction(stage):
    allowed = TA_REASONS if stage == 'title_abstract' else FT_REASONS
    codes = '\n'.join(f'{k}：{v}' for k, v in allowed.items())
    return (f'\n本次唯一筛选阶段：{stage}。exclude只允许以下primary_reason；'
            '其他阶段的编号不得使用。E14不是兜底排除选项。若没有明确合适理由，'
            '判uncertain并在uncertainties解释。非原始研究与主题无关已有专门代码。\n' + codes)
