"""Build a compact, source-only packet. No prior extraction or answers are read."""
from pathlib import Path
import json,re,hashlib,time

NUMBER=re.compile(r'^[+\-−]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+\-]?\d+)?[a-zA-Z*†]*$')
def build(pdf,output):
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
                sid=f'p{number:03d}r{j:03d}';cells=[]
                for idx,w in words:
                    raw=w[4]
                    if NUMBER.fullmatch(raw) or raw.lower()=='ns':
                        cells.append({'raw':raw,'bbox':[round(float(v),3) for v in w[:4]],'word_id':f'p{number:04d}w{idx:05d}'})
                records[sid]={'page':number,'text':text,'y':round(row['y'],2),'cells':cells}
                tail=' || '+','.join(f'c{k}={c["raw"]}' for k,c in enumerate(cells)) if cells else ''
                packet.append(f'[{sid}] {text}{tail}')
    data={'format':'source_line_packet_1','pdf_sha256':digest,'pdf':str(pdf.resolve()),'pages':len(doc) if not doc.is_closed else number,'rows':records,
          'source_accuracy_verified':False,'duration_seconds':time.monotonic()-started}
    (output/'source_lines.json').write_text(json.dumps(data,ensure_ascii=False,separators=(',',':')),encoding='utf-8')
    (output/'source_packet.txt').write_text('\n'.join(packet),encoding='utf-8')
    return data
