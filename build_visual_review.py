"""Recorded assistant pixel adjudication, kept outside the general OCR runtime."""
from pathlib import Path
from datetime import datetime,timezone
import hashlib,json
from bs4 import BeautifulSoup
ROOT=Path(__file__).resolve().parents[3]
OUT=ROOT/'reports/ocr_v160_local_20261112/round_01'
def read(p):return json.loads(p.read_text(encoding='utf-8'))
def sha(p):return hashlib.sha256(p.read_bytes()).hexdigest()
def save(p,x):p.write_text(json.dumps(x,ensure_ascii=False,indent=2),encoding='utf-8')

SCOPES={
 'N001_p02_table_01':'上下两段20个数值、标题及脚注上标a；不同列结构的绑定仍需分段处理。',
 'N001_p02_table_02':'7行处理描述和可见上标；未包含裁框外脚注定义。',
 'N001_p07_table_01':'35个数值或nd标记、7个处理标签和2004至2008年列。',
 'N002_p03_table_01':'5行×7列数据，含±两侧数值、单位及处理标签。',
 'N003_p03_table_01':'30个日期格、6个年份格、作物分组；3项自动脚注上标修改。',
 'N003_p04_table_01':'64个数值或不等式数据格、年份和种植/收获表头；跨列表头警报逐项对照。',
 'N003_p07_table_01':'64个数值或不等式数据格，包括SE、LSD和方差分析P值；跨列表头警报对照。',
 'N004_p05_table_01':'8行×2列数值和正负号；这是Figure 3内PCA嵌表。',
 'N004_p07_table_01':'4行、28个独立数字格及4个模型公式；不等式p值含<0.0004。',
 'N005_p04_table_01':'6行×7列数字及LSD显著性标记、两个地点分组。',
 'N005_p10_table_01':'8行×12列数据或标记、作物分组和SEM/LSD；原图0004*未见小数点。',
 'N006_p03_table_01':'9行×8列数值及显著性字母，作物和植株部位分组。',
 'N007_p02_table_01':'5行×11列数值或范围、土地利用类别和单位。n的独立性未核验。',
 'N008_p05_table_01':'12行×6列处理数据、3行F统计值、年份、显著性字母及表头。',
 'N008_p07_table_01':'12行×10列处理数据和3行F统计值/破折标记；年份、单位和上下标。',
 'N009_p09_table_02':'21行×6列数值或缺失标记、处理标签；千位空格与-26.37负值保留。',
 'N010_p05_table_01':'30行×8列数值、30个FD分类及土层范围；28个单位括号位置有OCR错误。',
 'N010_p06_table_01':'全表9个实际数据行、两个PCA分组、所有数字/空缺/模型标签；OCR错配标签并重复两行。',
 'N010_p08_table_01':'19行×6列数值及显著性字母、四组PC标签；原文ICL与ILC拼写照录。',
}

def main():
    dest=OUT/'reviewed';dest.mkdir(exist_ok=True);entries=[];allchanges=[]
    for key,scope in SCOPES.items():
        paper,region=key.split('_',1);rd=OUT/'results'/paper/region;record=read(rd/'record.json')
        original=rd/'candidate_table.html';raw=original.read_text(encoding='utf-8');soup=BeautifulSoup(raw,'html.parser')
        rows=soup.find_all('tr');changes=[]
        def replace(row,column,new,reason):
            cell=rows[row].find_all(['td','th'],recursive=False)[column];old=cell.decode_contents()
            cell.clear();cell.append(new)
            changes.append({'field':'cell_inner_html','row_zero_based':row,'cell_ordinal_zero_based':column,'old_value':old,'new_value':new,'reason':reason})
        if key=='N005_p10_table_01':
            assert '0.004' in rows[10].find_all('td')[2].get_text()
            replace(10,2,'0004*','原图显示0004*；保留原始字符串，不能自行推断为0.004。标准化数值待核实。')
        if key=='N008_p05_table_01':
            replace(0,4,r'$ R^{2}_{sorption} $','原图为R平方，下标sorption；OCR额外添加下标2并写成adsorption。')
            replace(0,6,r'$ R^{2}_{desorp} $','原图为R平方，下标desorp；删除OCR额外添加的下标2。')
        if key=='N010_p05_table_01':
            for n,tr in enumerate(rows):
                cells=tr.find_all(['td','th'],recursive=False)
                if cells and ('^{{-1)}}' in cells[0].get_text() or '^{{-3)}}' in cells[0].get_text()):
                    text=cells[0].get_text().replace('^{{-1)}}','^{{-1}}').replace('^{{-3)}}','^{{-3}}')
                    replace(n,0,text,'原图单位指数只含负整数；右括号位于指数外，删除OCR指数中的额外右括号。')
            assert len(changes)==28
        if key=='N010_p06_table_01':
            replace(3,0,'','原图分组标题行首列空白，PC 1a属于下一数据行。')
            replace(4,0,'PC 1a','原图Spherical行标签为PC 1a，数值0.129、1.289、451.0等。')
            replace(5,0,'PC 2a','原图Ne、1.001、1.001行标签为PC 2a。')
            replace(10,0,'','原图分组标题行首列空白，PC 1b属于下一数据行。')
            for row in [13,8]:
                old=str(rows[row]);rows[row].decompose()
                changes.append({'field':'whole_row','row_zero_based':row,'old_value':old,'new_value':None,'reason':'原图只有一个对应数据行，OCR连续重复输出；已逐行核对后在复核副本移除。'})
        d=dest/key;d.mkdir(exist_ok=True);reviewed=d/'reviewed_table.html'
        reviewed.write_text(str(soup) if changes else raw,encoding='utf-8')
        crop=OUT/'results'/paper/('page_'+region[1:3])/(region+'_crop.png')
        identity={k:record[k] for k in ['paper_id','pdf_page','source_sha256','source_bbox_points']}
        classification='corrected_in_review_copy' if changes else ('mixed_section_binding_unresolved' if key=='N001_p02_table_01' else 'no_substantive_error_found_in_checked_scope')
        entry={'id':key,**identity,'candidate_sha256':sha(original),'raw_ocr_sha256':sha(rd/'baseline/raw_table.html'),
               'crop_sha256':sha(crop),'reviewed_html_sha256':sha(reviewed),'reviewer_kind':'assistant_visual_review',
               'scope':scope,'classification':classification,'changes':len(changes),'source_accuracy_verified':False,'analysis_ready':False}
        if key=='N005_p10_table_01':entry['unresolved']={'source_string':'0004*','standardized_numeric_value':None,'reason':'印刷原文疑似缺少小数点；需作者或其他直接证据确认。'}
        for change in changes:
            change.update(id=key,source_version='1.6.0-local1',**identity,original_ocr_sha256=entry['raw_ocr_sha256'],
                          candidate_sha256=entry['candidate_sha256'],crop_sha256=entry['crop_sha256'],
                          review_status='assistant_pixel_checked_in_stated_scope',source_accuracy_verified=False,analysis_ready=False)
        save(d/'review.json',entry);save(d/'changes.json',changes);entries.append(entry);allchanges.extend(changes)
    summary={'reviewer_kind':'assistant_visual_review','recorded_utc':datetime.now(timezone.utc).isoformat(),
             'reviewed_regions':len(entries),'total_regions':40,'papers_covered':10,
             'all_10_automatic_alert_regions_reviewed':True,'all_4_automatic_markup_changes_reviewed':True,
             'regions_with_review_copy_corrections':4,'review_copy_edits':len(allchanges),'mixed_schema_binding_regions':1,
             'regions_without_substantive_error_found_in_scope':14,'unreviewed_regions':21,
             'scope':'19张裁图的可见表格内容由助手逐项对照，覆盖十篇及全部自动警报。未逐格核对其余21张，裁框外标题脚注、误差定义、独立重复数及试验家族未完整核验。',
             'source_accuracy_verified':False,'analysis_ready':False,'entries':entries}
    save(OUT/'visual_review.json',summary);save(OUT/'visual_corrections.json',allchanges)
    print(json.dumps({k:v for k,v in summary.items() if k!='entries'},ensure_ascii=False))
if __name__=='__main__':main()
