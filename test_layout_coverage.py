from layout_coverage import nested_box_to_page,padded_nested_box,fraction_overlap,native_caption_candidates,supplement_page
import pytest
import pymupdf as fitz
from PIL import Image

def test_nested_pixels_map_to_parent_pdf_rectangle():
 assert nested_box_to_page([20,10,180,90],[10,30,110,80],(200,100))==[20,35,100,75]

@pytest.mark.parametrize('box',[[-1,0,20,30],[0,0,201,100],[0,5,0,8],[10,30,5,40]])
def test_no_out_of_parent_coordinates(box):
 with pytest.raises(ValueError):nested_box_to_page(box,[0,0,100,100],(200,100))

def test_containment_deduplicates():
 assert fraction_overlap([0,0,10,10],[2,2,8,8])==1
 assert fraction_overlap([0,0,0,0],[2,2,8,8])==0

class Page:
 rotation=0;number=0;rect=fitz.Rect(0,0,400,600)
 def get_text(self,*args):return {'blocks':[{'lines':[{'bbox':[10,10,160,20],'spans':[{'text':'Table 2 Example'}]}]}]}
 def find_tables(self,**kw):raise AssertionError('existing caption must avoid finder')

def test_caption_above_existing_table_skips_native_finder():
 assert native_caption_candidates(Page(),[[10,30,200,100]])==([],[])

def test_rotated_native_fallback_abstains():
 p=Page();p.rotation=90
 assert native_caption_candidates(p,[])[0]==[]

def test_nested_candidates_bind_raw_parent_and_keep_semantic_review(tmp_path):
 class Result(dict):
  def save_to_json(self,path):__import__('pathlib').Path(path).write_text('{}')
 class Model:
  def predict(self,*args,**kwargs):return [Result(boxes=[{'label':'table','score':.8,'coordinate':[20,10,180,90]}])]
 p=Page();p.get_text=lambda *args:{'blocks':[]}
 image=tmp_path/'parent.png';Image.new('RGB',(200,100),'white').save(image)
 figure={'id':'p01_figure_01','raw_crop_file':str(image),'source_bbox_points':[10,30,110,80]}
 def crop(page,coordinate,dpi,destination,identifier):return {'source_bbox_points':[v*72/dpi for v in coordinate]}
 added,events=supplement_page(p,Model(),[figure],[],200,tmp_path,crop)
 assert len(added)==1 and added[0]['source_bbox_points']==[15,31,105,79]
 assert added[0]['nested_bbox_image_px']==[20,10,180,90]
 assert not added[0]['compiler_eligible'] and added[0]['parent_region']==figure['id']
 assert added[0]['localization_review_required']
 assert supplement_page(p,Model(),[figure],added,200,tmp_path,crop)[0]==[]

def test_raster_margin_retains_leftmost_glyph_and_clamps_to_parent():
 assert padded_nested_box([33,11,1014,916],(1022,916))==[0,0,1022,916]

def test_raster_margin_rejects_invalid_detector_box():
 with pytest.raises(ValueError):padded_nested_box([-1,0,10,10],(100,100))
