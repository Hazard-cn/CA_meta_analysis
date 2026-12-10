"""Copy deterministic v5.11 modules; never modify the tagged originals."""
import ast
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'production_extraction'
DEST = ROOT / 'extraction_v6' / 'legacy'
MODULES = ('contracts', 'gate', 'flag_rules', 'derived_fields', 'semantics',
           'evidence_rules', 'inventory_rules', 'inventory_policy', 'provenance',
           'coordinates', 'production_budget')

def main():
    DEST.mkdir(parents=True, exist_ok=True)
    (DEST / '__init__.py').write_text('"""Isolated deterministic v5.11 copies."""\n', 'utf8')
    manifest = []
    for name in MODULES:
        source = SRC / (name + '.py')
        text = source.read_text('utf-8-sig')
        for dependency in (*MODULES, 'common'):
            text = text.replace('from ' + dependency + ' import ', 'from .' + dependency + ' import ')
        if name in ('flag_rules', 'coordinates'):
            text = text.replace('Path(__file__).resolve().parent', "Path(__file__).resolve().parents[2] / 'production_extraction'")
        if name == 'gate':
            text = text.replace("keys=['experiment_id'", "keys=['carbon_pool','carbon_pool_label','timepoint_scope','crop_phase','experiment_id'")
            text = text.replace("unit_info(r.get('unit_reported',''))[0]", "(r.get('unit_standard') or unit_info(r.get('unit_reported',''))[0])")
        (DEST / source.name).write_text(text, 'utf8')
        manifest.append({'module': name, 'source': str(source), 'source_sha256': hashlib.sha256(source.read_bytes()).hexdigest(),
                         'copy_sha256': hashlib.sha256((DEST/source.name).read_bytes()).hexdigest()})
    # Assembly's IO and scope guard are deterministic and independent of provider state.
    tree = ast.parse((SRC / 'assemble.py').read_text('utf8'))
    functions = [ast.unparse(n) for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in ('csv_write', 'scope_guard')]
    (DEST/'assembly_io.py').write_text('import os, uuid, re\nfrom pathlib import Path\nfrom .common import packed, read\nfrom .semantics import normalize_unit\nimport csv\n'+'\n\n'.join(functions)+'\n', 'utf8')
    # Frozen Tier-1 schemas, without metadata_bd's provider-capable imports.
    source = (SRC/'metadata_bd.py').read_text('utf8')
    start = source.index("STRING=")
    end = source.index("BD_FIELDS=")
    (DEST/'metadata_schema.py').write_text('from .contracts import obj, arr, N, I, PROV\n'+source[start:end], 'utf8')
    (DEST/'COPY_MANIFEST.json').write_text(json.dumps(manifest, indent=2)+'\n', 'utf8')

if __name__ == '__main__':
    main()
