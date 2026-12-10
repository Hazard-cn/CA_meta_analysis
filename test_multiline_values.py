"""Adversarial repair checks; real source references are tested in corpus replay."""
from multiline_values import repair_from_source
import copy

def fixture():
 header='<tr><td rowspan="2">Group</td><td colspan="2">Yield</td><td colspan="2">Height</td></tr><tr><td>A</td><td>B</td><td>A</td><td>B</td></tr>'
 blocks=[];rows=[];new=[]
 for i,label in enumerate(['Alpha','Beta','Gamma']):
  means=[str(i*10+j+1) for j in range(4)];values=[m+'±0.1' for m in means]
  blocks.append({'labels':[label],'values':values})
  rows+=['<tr><td rowspan="2">'+label+'</td>'+''.join('<td>'+m+'</td>' for m in means)+'</tr>', '<tr>'+''.join('<td>±0.1</td>' for _ in means)+'</tr>']
  new.append('<tr><td>'+label+'</td>'+''.join('<td>'+v+'</td>' for v in values)+'</tr>')
 return '<table>'+header+''.join(rows)+'</table>',{'candidate':'present','blocks':blocks,'left_headers':['Group'],'column_paths':[['Yield','A'],['Yield','B'],['Height','A'],['Height','B']],'body_html':''.join(new)}

def test_exact_mean_label_and_header_binding_repairs():
 raw,e=fixture();fixed,changes,a=repair_from_source(raw,e)
 assert a['applied'] and len(changes)==1 and '11±0.1' in fixed
 assert fixed.count('<tr>')==5

def test_header_group_mismatch_abstains_even_with_same_vocabulary():
 raw,e=fixture();e['column_paths'][1]=['Height','B']
 assert not repair_from_source(raw,e)[1]

def test_mean_change_never_authorizes_rebinding():
 raw,e=fixture();raw=raw.replace('<td>11</td>','<td>99</td>')
 assert repair_from_source(raw,e)[0]==raw

def test_label_change_never_authorizes_rebinding():
 raw,e=fixture();raw=raw.replace('Beta','Other')
 assert not repair_from_source(raw,e)[1]

def test_existing_one_line_values_not_rebuilt():
 raw,e=fixture();fixed,_,_=repair_from_source(raw,e)
 assert not repair_from_source(fixed,e)[1]

def test_duplicate_identical_means_are_ambiguous():
 raw,e=fixture();e['blocks'][1]['values']=e['blocks'][0]['values'][:]
 assert not repair_from_source(raw,e)[1]
