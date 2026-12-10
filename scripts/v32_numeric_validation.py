"""Revalidate opt-in OCR lexical receipts before using a numeric validation view.

Core/ledger files retain exact raw strings. Only a transient view enters the
unchanged numeric contract, after source identity, annotation and type checks.
"""
import copy
from pathlib import Path
from v32_common import load,digest
from v32_ocr_numbers import parse,validate_format,canonical_number

def view(folder,core,ledger=None):
    folder=Path(folder);path=folder/'v32_numeric_formats.json'
    if not path.exists():return core,ledger,False
    records=load(path)
    found=[r for r in records if r['arm_observation_id']==core.get('arm_observation_id')]
    if not found:return core,ledger,False
    if len(found)!=1:raise ValueError('Duplicate numeric format receipts')
    r=found[0]
    from external_table_sources import load_packet
    from shared_materialize import check_source_evidence
    if r['packet_sha256']!=digest(folder/'semantic_input/source_lines.json'):raise ValueError('OCR numeric packet hash changed')
    packet=load_packet(folder,{'external_table_package_sha256':r['package_sha256']})
    if digest(packet['pdf'])!=packet['pdf_sha256']:raise ValueError('OCR numeric PDF hash changed')
    cell=packet['rows'][r['line']]['cells'][r['index']]
    if cell.get('origin')!='external_table' or cell.get('slot_status')!='anchor':raise ValueError('Numeric source must be an accepted anchor cell')
    if r['raw']!=cell['raw'] or core.get('value_raw')!=r['raw'] or core.get('unit_reported')!=r['unit']:
        raise ValueError('Numeric receipt differs from frozen source or core raw value/unit')
    validate_format(r['format'],lambda e:check_source_evidence(folder,e))
    parsed=parse(r['raw'],r['unit'],r['format'])
    if core.get('significance_letter','')!=parsed['mean_annotation']:raise ValueError('OCR annotation changed or lost')
    if parsed['uncertainty'] is not None:
        if core.get('uncertainty_type') not in ('SD','SE','SEM'):raise ValueError('Reported OCR uncertainty cannot be marked absent')
        kind=r['format'].get('parenthetical_uncertainty')
        if kind and core.get('uncertainty_type')!=kind:raise ValueError('OCR uncertainty type differs from source legend')
    c=copy.deepcopy(core);c.update(value_raw=canonical_number(parsed),significance_letter='')
    l=copy.deepcopy(ledger)
    if l is not None:
        if l.get('value_raw')!=r['raw'] or l.get('unit_reported')!=r['unit']:raise ValueError('Ledger raw source/unit differs from OCR receipt')
        l['value_raw']=canonical_number(parsed)
    return c,l,True

def validate(folder,core,evidence,ledger=None,**kwargs):
    from numeric_contract import validate_numeric_contract
    try:c,l,used=view(folder,core,ledger)
    except Exception as exc:return {'errors':['V3.2 OCR source binding: '+str(exc)],'blockers':[]}
    if used:kwargs['significance_evidence']=None
    return validate_numeric_contract(c,evidence,ledger=l,**kwargs)

def printed(folder,ledger,core,**kwargs):
    from numeric_contract import validate_printed_value
    try:
        if core:_,ledger,_=view(folder,core,ledger)
    except Exception as exc:return {'errors':['V3.2 OCR ledger binding: '+str(exc)],'blockers':[]}
    return validate_printed_value(ledger.get('value_raw'),ledger.get('value_reported'),ledger.get('unit_reported'),**kwargs)
