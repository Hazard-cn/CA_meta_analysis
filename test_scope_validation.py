from scope_validation import scope_alerts

def table(row):
 return '<table><tr><th>Variable</th><th>CT</th><th>NT</th></tr>'+row+'</table>'

def test_numeric_merge_repeats_no_values_and_flags_label_conflict():
 a=scope_alerts(table('<tr><td>Years in NT</td><td colspan="2">8</td></tr>'))
 assert len(a)==1 and a[0]['possible_scope_overreach']
 assert a[0]['row_label_matches_headers']==['NT'] and a[0]['other_spanned_headers']==['CT']
 assert a[0]['anchor_only'] and not a[0]['automatic_edit']

def test_shared_numeric_scope_is_alert_not_confirmed_error():
 a=scope_alerts(table('<tr><td>Fertilizer</td><td colspan="2">110</td></tr>'))
 assert len(a)==1 and not a[0]['possible_scope_overreach']

def test_unmerged_missing_cell_stays_missing():
 assert scope_alerts(table('<tr><td>Years in NT</td><td></td><td>8</td></tr>'))==[]

def test_numeric_heading_not_treated_as_observation():
 assert scope_alerts('<table><tr><th colspan="3">2012</th></tr><tr><td>CT</td><td>8</td><td>9</td></tr></table>')==[]

def test_numeric_rowspan_is_flagged_without_filling_rows():
 a=scope_alerts(table('<tr><td>CT</td><td rowspan="2">5</td><td>6</td></tr><tr><td>NT</td><td>7</td></tr>'))
 assert len(a)==1 and a[0]['rowspan']==2
