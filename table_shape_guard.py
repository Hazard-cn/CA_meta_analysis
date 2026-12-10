"""Non-mutating incomplete-row alarms, independent of PDF text quality."""
import re
from bs4 import BeautifulSoup
from audit import parse


def table_shape_guard(raw):
    findings=[]
    for panel,table in enumerate(BeautifulSoup(raw,'html.parser').find_all('table'),1):
        try:grid=parse(str(table))
        except ValueError as e:
            findings.append({'panel':panel,'kind':'invalid_output_grid','reason':str(e),'confirmed_error':False});continue
        for row in range(grid['rows']):
            anchors=[c for c in grid['cells'] if c['row']==row]
            numeric=sum(bool(re.search(r'\d',BeautifulSoup(c['html'],'html.parser').get_text())) for c in anchors)
            if numeric<3:continue
            missing=[col for col in range(grid['columns']) if (row,col) not in grid['occupied']]
            if missing:
                findings.append({'panel':panel,'kind':'incomplete_numeric_row_occupancy','row_zero_based':row,
                    'grid_columns':grid['columns'],'unoccupied_columns_zero_based':missing,
                    'reason':'A short row may shift all later values; missing locations cannot be inferred from the right-edge gap.',
                    'confirmed_error':False,'automatic_edit':False})
    return findings
