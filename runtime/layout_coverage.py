"""Conservative localization supplements; native text never supplies values."""
import re,hashlib
from pathlib import Path
import pymupdf as fitz

def fraction_overlap(a,b):
 a,b=fitz.Rect(a),fitz.Rect(b);den=min(a.get_area(),b.get_area())
 return (a&b).get_area()/den if den>0 else 0

def native_caption_candidates(page,existing):
 if page.rotation:return [],['rotated_page_native_fallback_not_supported']
 captions=[]
 for block in page.get_text('dict')['blocks']:
  for line in block.get('lines',[]):
   text=''.join(s['text'] for s in line['spans']).strip()
   if re.match(r'^(?:Table|TABLE|Tab\.)\s+\d+[A-Za-z]?(?:\b|[.:])',text):captions.append((text,fitz.Rect(line['bbox'])))
 if not captions:return [],[]
 # A caption just above an existing crop already has a localization. Avoid
 # running a native table finder on every ordinary table page.
 captions=[(text,c) for text,c in captions if not any(
  -8 <= fitz.Rect(b).y0-c.y1 <= 80 and
  min(c.x1,fitz.Rect(b).x1)>max(c.x0,fitz.Rect(b).x0) for b in existing)]
 if not captions:return [],[]
 candidates=[];unresolved=[]
 # Horizontal rules and native column alignments propose a rectangle. The
 # downstream image model, not potentially corrupt PDF glyph encodings,
 # reads the content inside that rectangle.
 finder=page.find_tables(vertical_strategy='text',horizontal_strategy='lines')
 for table in finder.tables:
  box=fitz.Rect(table.bbox)
  if table.row_count<3 or table.col_count<3 or box.width<page.rect.width*.2 or box.height<24:continue
  nearest=[(text,c) for text,c in captions if 0<=box.y0-c.y0<=100 and min(box.x1,c.x1)>max(box.x0,c.x0)]
  if not nearest:continue
  text,caption=max(nearest,key=lambda v:v[1].y0)
  if any(fraction_overlap(box,x)>.7 for x in existing):continue
  expanded=fitz.Rect(min(box.x0,caption.x0),caption.y0,max(box.x1,caption.x1),box.y1)&page.rect
  if any(fraction_overlap(expanded,x['source_bbox_points'])>.85 for x in candidates):continue
  candidates.append({'kind':'table','source_bbox_points':list(expanded),'localization_method':'caption_and_horizontal_rules_native_proposal',
    'caption_evidence':text,'native_table_shape_proposal':[table.row_count,table.col_count],
    'native_values_used':False,'source_accuracy_verified':False,'localization_review_required':True})
 for text,c in captions:
  if not any(b[1]<=c.y0<=b[3] and max(c.x0,b[0])<min(c.x1,b[2]) for b in existing) and not any(x['caption_evidence']==text for x in candidates):
   unresolved.append({'caption':text,'bbox':list(c),'reason':'caption_without_bound_table_candidate'})
 return candidates,unresolved

def nested_box_to_page(coordinate,parent_bbox,raw_image_size):
 """Map unrotated parent crop pixels to rendered-page PDF points."""
 b=fitz.Rect(parent_bbox);w,h=raw_image_size
 if w<=0 or h<=0:raise ValueError('invalid parent size')
 x0,y0,x1,y1=map(float,coordinate)
 if not (0<=x0<x1<=w and 0<=y0<y1<=h):raise ValueError('nested box outside parent image')
 return [b.x0+x0*b.width/w,b.y0+y0*b.height/h,b.x0+x1*b.width/w,b.y0+y1*b.height/h]

def padded_nested_box(coordinate,raw_image_size):
 """Keep edge glyphs inside a raster inset; never extend beyond its parent."""
 w,h=raw_image_size
 nested_box_to_page(coordinate,[0,0,w,h],raw_image_size)
 x0,y0,x1,y1=map(float,coordinate)
 px=max(8,w*.05);py=max(8,h*.05)
 return [max(0,x0-px),max(0,y0-py),min(w,x1+px),min(h,y1+py)]


def supplement_page(page,model,figures,targets,dpi,destination,cropper):
 """Add source-bound candidates without replacing any original detection.

 Whole figure crops only: the held-out tiling probe produced partial tables.
 New candidates remain semantically unclassified and compiler-ineligible.
 """
 from PIL import Image
 added=[];events=[];page_num=page.number+1
 existing=[t['source_bbox_points'] for t in targets]
 try:
  proposed,unresolved=native_caption_candidates(page,existing)
  events.extend(unresolved)
 except Exception as exc:
  proposed=[];events.append({'reason':'native_localization_proposal_failed','error':type(exc).__name__+': '+str(exc)})
 def add(box,method,metadata):
  if any(fraction_overlap(box,b)>.7 for b in existing):return False
  identifier=f'p{page_num:02d}_table_supplement_{len(added)+1:02d}'
  rec={'id':identifier,'pdf_page':page_num,'kind':'table',
       'localization_method':method,'localization_review_required':True,
       'semantic_role':'unclassified_table_candidate','compiler_eligible':False,
       'source_accuracy_verified':False,**metadata}
  rec.update(cropper(page,[v*dpi/72 for v in box],dpi,destination,identifier))
  added.append(rec);existing.append(rec['source_bbox_points']);return True
 for candidate in proposed:
  add(candidate['source_bbox_points'],candidate['localization_method'],
      {k:v for k,v in candidate.items() if k not in {'kind','source_bbox_points','localization_method'}})
 for figure in figures:
  image=figure['raw_crop_file']
  with Image.open(image) as im:size=im.size
  if min(size)<64:
   events.append({'parent_region':figure['id'],'reason':'figure_too_small_for_nested_localization'});continue
  try:
   result=list(model.predict(str(image),layout_shape_mode='rect'))[0]
   result.save_to_json(str(destination/(figure['id']+'_nested_layout.json')))
   boxes=[b for b in result['boxes'] if b['label']=='table' and float(b['score'])>=.5]
   for b in sorted(boxes,key=lambda b:(float(b['coordinate'][1]),float(b['coordinate'][0]))):
    padded=padded_nested_box(b['coordinate'],size)
    box=nested_box_to_page(padded,figure['source_bbox_points'],size)
    add(box,'whole_figure_secondary_table_detection',{'parent_region':figure['id'],
        'parent_crop_sha256':hashlib.sha256(Path(image).read_bytes()).hexdigest(),
        'nested_bbox_image_px':list(map(float,b['coordinate'])),'nested_detection_score':float(b['score']),
        'padded_nested_bbox_image_px':padded,'raster_edge_margin_fraction':.05,
        'semantic_role':'figure_embedded_candidate_requires_role_review'})
   events.append({'parent_region':figure['id'],'reason':'nested_localization_checked',
                  'table_candidates':len(boxes),'no_table_found_is_not_coverage_proof':True})
  except Exception as exc:
   events.append({'parent_region':figure['id'],'reason':'nested_localization_failed','error':type(exc).__name__+': '+str(exc)})
 return added,events
