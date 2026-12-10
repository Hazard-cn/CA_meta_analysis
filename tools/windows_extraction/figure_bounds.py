"""Locate a figure from its printed caption. Return no location where competing choices are ambiguous."""
import math,re
import fitz
def locate(page,asset):
    name=str(asset.get('locator',''))+' '+str(asset.get('caption',''))[:60]
    m=re.search(r'\bFig(?:ure)?s?\.?\s*([A-Za-z]?\d+)',name,re.I)
    if not m:return None
    lead=re.compile(r'^\s*Fig(?:ure)?\.?\s*'+re.escape(m[1])+r'(?:\s*[.:]|\s+|\()',re.I)
    captions=[fitz.Rect(b[:4]) for b in page.get_text('blocks') if lead.match(b[4])]
    images=[fitz.Rect(im['bbox']) for im in page.get_image_info() if im['width']>100 and im['height']>100]
    if not captions:return None
    if not images:
        images=[r for r in page.cluster_drawings(x_tolerance=8,y_tolerance=8) if r.width>55 and r.height>35]
    def sep(a,b):
        dx=max(0,a.x0-b.x1,b.x0-a.x1);dy=max(0,a.y0-b.y1,b.y0-a.y1)
        return math.hypot(dx,dy)+(8 if a.y0>b.y0 else 0)
    ranked=sorted(((min(sep(r,c) for c in captions),i,r) for i,r in enumerate(images)),key=lambda x:x[:2])
    if not ranked or ranked[0][0]>50 or (len(ranked)>1 and ranked[1][0]-ranked[0][0]<4):return None
    rect=ranked[0][2]&page.rect;s=page.rect
    return [max(0,rect.x0/s.width),max(0,rect.y0/s.height),min(1,rect.x1/s.width),min(1,rect.y1/s.height)]
