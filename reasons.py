"""Stage-local reason vocabulary. Aliases change labels, not scientific criteria."""
TA_REASONS = {
    'TA01': '主题明显与农田保护性农业无关', 'TA02': '明确非农田作物系统',
    'TA03': '研究实际处理明确不涉及耕作、作物残茬、轮作三组件',
    'TA04': '明确没有实际管理比较组；survey身份不豁免，摘要未写清比较不等于没有',
    'TA06': '明确非原始研究，如纯综述、汇总他人研究',
    'TA07': '明确只有非田间处理或纯模拟，没有合格实测子比较；观察性调查不因此排除',
    'TA08': '明确非期刊原始研究文章，如会议论文集、学位论文、书评或图书通告',
    'TA09': '自身研究明确不是常规与保护性管理的实际比较，如仅背景提CA或采纳意愿调查',
    'TA11': '实际研究作物明确全部超出RR稿范围；作物不明或混合含目标作物不得使用',
    'TA10': '现有代码未覆盖的明确不符合；须指出违反的既有条件，不得新增标准或用缺数据排除',
}
FT_REASONS = {
    'E01': '非田间处理环境（不用于survey或mixed）', 'E02': '明确无合格常规管理对照；未说明身份不能作为缺失证据',
    'E04': '仅模型研究，无合格田间或survey部分', 'E05': '耕作、残茬、轮作三组件完全不涉及',
    'E06': '全文明确无任何目标结局', 'E12': '仅独立室内处理，无可归属田间处理的结果（不用于survey或mixed）',
    'E13': '明确不合格出版类型，如会议论文集、学位论文、书评、图书通告', 'E15': '主题明显与农田保护性农业无关',
    'E16': '明确非农田作物系统', 'E17': '明确没有实际管理比较组；不因survey身份豁免',
    'E18': '明确非原始研究，如纯综述、汇总他人研究；原始survey不是综述',
    'E19': '自身研究明确不是常规与保护性管理的实际比较，仅背景提及或采纳意愿等',
    'E21': '全文确认无属于RR目标作物或种植体系的合格子比较',
    'E20': '模型综合判断的其他明确不符合；必须说明既有条件、检查范围及无合格子比较',
}
DEFER = {'E03', 'E07', 'E08', 'E09', 'E10', 'E11', 'E14'}
EQUIVALENT = {'TA01': 'E15', 'TA02': 'E16', 'TA03': 'E05', 'TA04': 'E17',
              'TA05': 'E06', 'TA06': 'E18', 'TA08': 'E13', 'TA09': 'E19', 'TA10': 'E20', 'TA11': 'E21'}


def normalize_reason(code, stage):
    allowed = TA_REASONS if stage == 'title_abstract' else FT_REASONS
    mapping = {v: k for k, v in EQUIVALENT.items()} if stage == 'title_abstract' else EQUIVALENT
    normalized = mapping.get(code, code) if code not in allowed else code
    return normalized, normalized in allowed


def stage_instruction(stage):
    allowed = TA_REASONS if stage == 'title_abstract' else FT_REASONS
    codes = '\n'.join(f'{k}：{v}' for k, v in allowed.items())
    first_round = ('\n当前只做第一轮初筛：include和uncertain均暂留，明确exclude直接排除。'
                   '必须输出initial_assessment和crop_assessment。仅目标结局未报告或摘要只报告范围外指标，均转全文，不得用TA05/TA10排除。作物不明或混合含目标作物不得用TA11排除。\n'
                   if stage == 'title_abstract' else '')
    return (first_round + f'\n本次唯一筛选阶段：{stage}。exclude只允许以下primary_reason；'
            '其他阶段的编号不得使用。E14不是兜底排除选项。明确不符合但代码不贴切时，'
            '可用当前阶段TA10或E20并具体解释；信息不足仍uncertain。\n' + codes)
