"""One bounded retry: add ruling in reviewed whitespace, preserve source pixels."""
from pathlib import Path
import json,hashlib,shutil
from PIL import Image,ImageDraw

def prepare(root):
    root=Path(root);src=root/'input';dest=root/'retry_input'
    if dest.exists():raise ValueError('Retry input already exists; never mutate an earlier attempt')
    shutil.copytree(src,dest)
    m=json.loads((dest/'manifest.json').read_text(encoding='utf-8'))
    region=next(r for r in m['regions'] if r['key']=='A7118_p06_table_01')
    tile=next(t for t in region['tiles'] if t['file'].endswith('tile_02.png'))
    file=dest/tile['file'];before=hashlib.sha256(file.read_bytes()).hexdigest()
    assert before==tile['sha256']
    im=Image.open(file).convert('RGB');draw=ImageDraw.Draw(im)
    profile=region['geometry_profile'];scale=im.width/profile['x'][-1];offset=profile['y'][5]
    horizontal=[round((y-offset)*scale) for y in profile['y'][5:]]
    vertical=[round(x*scale) for x in profile['x']]
    for y in horizontal:draw.line((0,min(y,im.height-1),im.width-1,min(y,im.height-1)),fill='black',width=1)
    for x in vertical:draw.line((min(x,im.width-1),0,min(x,im.width-1),im.height-1),fill='black',width=1)
    im.save(file);tile['sha256']=hashlib.sha256(file.read_bytes()).hexdigest()
    tile['retry_preprocessing']={'method':'add_one_pixel_ruling_in_reviewed_whitespace','original_tile_sha256':before,'horizontal_y':horizontal,'vertical_x':vertical,'no_text_or_values_added':True}
    (dest/'manifest.json').write_text(json.dumps(m,ensure_ascii=False,indent=2),encoding='utf-8')
    return tile

if __name__=='__main__':print(json.dumps(prepare('/content/ocr6_v141'),ensure_ascii=False))
