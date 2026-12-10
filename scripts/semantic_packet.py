"""Build a compact, source-only packet. No prior extraction or answers are read."""
from pathlib import Path
import json,re,hashlib,time

NUMBER=re.compile(r'^[+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?[a-zA-Z*†]*$')
def numeric_cells(words, page, include_uncertainty=False):
    """Optionally retain printed +/- expressions with every original word/bbox."""
    from numeric_contract import parse_printed_number
    cells=[];position=0
    while position<len(words):
        span=1;raw=words[position][1][4];combined=False
        if include_uncertainty:
            for count in range(min(3,len(words)-position),0,-1):
                candidate=' '.join(w[4] for _,w in words[position:position+count])
                if '±' not in candidate and '+/-' not in candidate:
                    continue
                parsed=parse_printed_number(candidate)
                if parsed['status']=='parsed' and parsed['uncertainty'] is not None:
                    span,raw,combined=count,candidate,True
                    break
        selected=words[position:position+span]
        if NUMBER.fullmatch(raw) or raw.lower()=='ns' or combined:
            idx,w=selected[0]
            box=[min(v[1][0] for v in selected),min(v[1][1] for v in selected),
                 max(v[1][2] for v in selected),max(v[1][3] for v in selected)]
            cell={'raw':raw,'bbox':[round(float(v),3) for v in box],'word_id':f'p{page:04d}w{idx:05d}'}
            if combined:
                cell['source_words']=[{'raw':w[4],'bbox':[round(float(v),3) for v in w[:4]],
                                       'word_id':f'p{page:04d}w{i:05d}'} for i,w in selected]
            cells.append(cell)
        position+=span
    return cells


def build(pdf,output,include_uncertainty=False):
    import fitz
    pdf=Path(pdf);output=Path(output)
    if output.exists():raise FileExistsError(output)
    output.mkdir(parents=True)
    started=time.monotonic();digest=hashlib.sha256(pdf.read_bytes()).hexdigest()
    records={};packet=['SOURCE PACKET: original text and indexed numeric words; all provisional until page-image verification.',
       'Each line has a stable source ID. c0,c1,... index numeric/ns words on THAT line, not global table columns. Do not retype table values.']
    with fitz.open(pdf) as doc:
        for number,page in enumerate(doc,1):
            rows=[]
            for i,w in sorted(enumerate(page.get_text('words',sort=True)),key=lambda iw:((iw[1][1]+iw[1][3])/2,iw[1][0])):
                cy=(w[1]+w[3])/2
                if not rows or abs(cy-rows[-1]['y'])>2.0:rows.append({'y':cy,'words':[]})
                rows[-1]['words'].append((i,w))
            packet.append(f'\n=== PDF PAGE {number} ===')
            for j,row in enumerate(rows):
                words=sorted(row['words'],key=lambda iw:iw[1][0]);text=' '.join(w[4] for _,w in words)
                sid=f'p{number:03d}r{j:03d}';cells=numeric_cells(words,number,include_uncertainty)
                records[sid]={'page':number,'text':text,'y':round(row['y'],2),'cells':cells}
                tail=' || '+','.join(f'c{k}={c["raw"]}' for k,c in enumerate(cells)) if cells else ''
                packet.append(f'[{sid}] {text}{tail}')
    data={'format':'source_line_packet_1','pdf_sha256':digest,'pdf':str(pdf.resolve()),'pages':len(doc) if not doc.is_closed else number,'rows':records,
          'source_accuracy_verified':False,'duration_seconds':time.monotonic()-started}
    if include_uncertainty:
        data['numeric_tokenization']='source_sd_se_1'
    (output/'source_lines.json').write_text(json.dumps(data,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    (output/'source_packet.txt').write_text('\n'.join(packet),encoding='utf-8')
    return data
