import hashlib
import json
from pathlib import Path
from .legacy.common import packed, read, save

ROOT = Path(__file__).resolve().parents[1]
CODE = ROOT / 'extraction_v6'
PAIRING_REPORT = ROOT / 'reports/pairing_ocr_20261205'
PAIRING_RUNS = Path('D:/CA_meta_analysis/reports/pairing_ocr_20261205/runs')
RUN = ROOT / 'reports/v6_dev30_pilot_20261130'
STEP2 = ROOT / 'reports/v5_11_step2_20261130'
BENCHMARK = ROOT / 'production_extraction/benchmarks'
PLAN_SHA256 = '226d04d51d5b70d48df40c1b68172de8b4e518fc983a4ead125d804412b43d87'
MODEL = 'gpt-6.1-terra'
PROVISIONAL = {
 'scope_status': 'provisional', 'source_accuracy_verified': False, 'analysis_ready': False,
 'defaults': {
  'time': 'Use author seasonal aggregate; otherwise one repeated-measures block; no date pairs or code pooling.',
  'reference': 'Exclude non-cropped grass, pasture and native vegetation references.',
  'crop_phase': 'Match the same crop and phase; exclude manual section 2 non-target crops; surveys deferred.',
  'outcomes': 'All manual section 4 targets; grain yield, bulk SOC and SOC fractions/bound C reported separately.',
  'carbon': 'Explicit carbon_pool and carbon_pool_label; fractions and bound C never bulk SOC.',
  'water': 'Exclude WFPS and signed water depletion with rule codes.',
  'aggregation': 'Keep author-reported levels and label marginals; no code pooling.',
  'metadata': 'Rules a-e; silence is unclear; residue from Methods verbs; printed coordinate parts converted in code; validate vocabularies.'}}

def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for part in iter(lambda: f.read(1024*1024), b''):
            h.update(part)
    return h.hexdigest()

def digest(value):
    return hashlib.sha256(packed(value).encode()).hexdigest()

def allowed(path):
    path = Path(path).resolve()
    if not any(path.is_relative_to(root.resolve()) for root in (RUN, CODE, PAIRING_REPORT, PAIRING_RUNS)):
        raise ValueError('Write outside allowed v6 paths')
    return path

def write(path, value):
    save(allowed(path), value)

def textfile(path, text):
    path = allowed(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, 'utf8')
