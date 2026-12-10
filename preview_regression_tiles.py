from pathlib import Path
import json,pymupdf
from PIL import Image,ImageDraw
from test_general import source,CASES,OLD,ROOT
from tiling import make_tiles
out=ROOT/'reports/ocr_general_v150_20261112/regression_tiles';out.mkdir(exist_ok=True);summary=[]
for paper,region in CASES:
    g,raw,t=source(paper,region);dest=out/(paper+'_'+region);dest.mkdir(exist_ok=True)
    with pymupdf.open(OLD/paper/'source.pdf') as d:
        pix=d[t['pdf_page']-1].get_pixmap(dpi=300,clip=pymupdf.Rect(t['source_bbox_points']),alpha=False)
        im=Image.frombytes('RGB',(pix.width,pix.height),pix.samples).rotate(-t['orientation']['rotation_clockwise'],expand=True);im.save(dest/'source300.png')
    tiles,method=make_tiles(dest/'source300.png',g,dest)
    (dest/'tiles.json').write_text(json.dumps(tiles,indent=2))
    summary.append({'key':paper+'_'+region,'tiles':len(tiles),'method':method,'shapes':[[t['expected_rows'],t['expected_columns']] for t in tiles]})
print(json.dumps(summary))
