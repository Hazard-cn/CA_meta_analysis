"""Read-only hardware/precision observations and comparable benchmark summaries."""
import csv
import json
import math
import re
import subprocess
from collections import Counter
from pathlib import Path


def parse_gpu_inventory(raw):
    rows = list(csv.reader(raw.strip().splitlines(), skipinitialspace=True))
    if not rows or len(rows[0]) != 4:
        raise RuntimeError('无法读取GPU信息，请确认Colab已连接NVIDIA GPU运行时。')
    name, memory, driver, capability = [x.strip() for x in rows[0]]
    if not re.fullmatch(r'\d+\.\d+', capability):
        raise RuntimeError('无法识别GPU计算能力：' + capability)
    cc = tuple(int(x) for x in capability.split('.'))
    if cc < (7, 5):
        raise RuntimeError('当前PaddlePaddle 3.3环境要求计算能力至少7.5；实际GPU：' + name)
    # Blackwell requires the cu129 wheel. H100/A100/L4/T4 retain cu126.
    blackwell = cc[0] >= 10 or 'blackwell' in name.lower()
    gpu = {'name': name, 'memory_total_mib': int(float(memory)),
           'driver_version': driver, 'compute_capability': capability,
           'paddle_cuda_profile': 'cu129' if blackwell else 'cu126'}
    gpu['output_key'] = re.sub(r'[^A-Za-z0-9]+', '_', name).strip('_') + '_' + str(gpu['memory_total_mib']) + 'MiB'
    return gpu


def with_driver_support(gpu, smi_report):
    match = re.search(r'CUDA Version:\s*(\d+)\.(\d+)', smi_report)
    if not match:
        raise RuntimeError('无法读取驱动支持的CUDA版本，请检查nvidia-smi输出。')
    supported = (int(match[1]), int(match[2]))
    minimum = (12, 9) if gpu['paddle_cuda_profile']=='cu129' else (12, 6)
    if supported < minimum:
        raise RuntimeError(f"实际GPU为{gpu['name']}，选用{gpu['paddle_cuda_profile']}安装包，但驱动显示CUDA {supported[0]}.{supported[1]}。请使用Colab最新运行时，或更换GPU后重新运行全部单元格。")
    return {**gpu, 'driver_cuda_max': f'{supported[0]}.{supported[1]}'}


def gpu_identity():
    try:
        raw = subprocess.check_output(['nvidia-smi', '--query-gpu=name,memory.total,driver_version,compute_cap',
                                       '--format=csv,noheader,nounits'], text=True)
        report = subprocess.check_output(['nvidia-smi'], text=True)
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError('未能读取NVIDIA GPU。请连接GPU运行时后重新运行全部单元格。') from exc
    return with_driver_support(parse_gpu_inventory(raw), report)


def model_precision(model):
    """Inspect tensor metadata only; do not cast, transfer or evaluate tensors."""
    report = {'observed': False, 'declared_dtype': None, 'parameter_elements_by_dtype': {},
              'parameter_tensors_by_dtype': {}, 'inspection_error': None}
    try:
        predictor = model.paddlex_pipeline.vl_rec_model
        report['predictor_class'] = type(predictor).__name__
        report['declared_dtype'] = str(getattr(predictor, 'dtype', 'unknown'))
        report['observed_batch_size'] = getattr(getattr(predictor, 'batch_sampler', None), 'batch_size', None)
        elements, tensors = Counter(), Counter()
        for _, param in predictor.infer.named_parameters():
            dtype = str(param.dtype)
            elements[dtype] += math.prod(int(d) for d in param.shape)
            tensors[dtype] += 1
        report['parameter_elements_by_dtype'] = dict(elements)
        report['parameter_tensors_by_dtype'] = dict(tensors)
        report['observed'] = bool(tensors)
    except Exception as exc:
        report['inspection_error'] = type(exc).__name__ + ': ' + str(exc)
    return report


def benchmark_summary(config, records, diagnostics, error=None):
    reference = json.loads(Path(__file__).with_name('t4_reference.json').read_text(encoding='utf-8'))
    fresh = [r for r in records if not r.get('reused')]
    phases = {'scan': [], 'recognize': []}
    for receipt in diagnostics:
        for phase in phases:
            if phase in receipt.get('phases', {}):
                phases[phase].append(receipt['phases'][phase])
    phase_seconds = {p: sum(x['wall_seconds'] for x in rows) for p, rows in phases.items()}
    current_hashes = {r['paper']: r['source_sha256'] for r in fresh}
    input_match = current_hashes == reference['source_sha256']
    table_count = sum(r['table_count'] for r in fresh)
    settings_match = all(config.get(k) == v for k, v in reference['ocr_settings'].items())
    diagnostics_complete = ({r.get('batch') for r in fresh} == {r.get('batch') for r in diagnostics})
    comparable = (error is None and diagnostics_complete and input_match and settings_match and len(fresh) == len(records)
                  and len(records) == config['total_selected']
                  and all(r['status'] == 'complete' for r in records)
                  and table_count == reference['regions']
                  and all(phases.values())
                  and all(x['exit_code'] == 0 for rows in phases.values() for x in rows))
    total = sum(phase_seconds.values())
    predicted = sum(r.get('sum_predict_seconds', 0) for r in fresh)
    peaks = {}
    for key in ['peak_worker_rss_bytes', 'peak_device_used_bytes', 'peak_worker_gpu_bytes']:
        values = [x[key] for rows in phases.values() for x in rows if x.get(key) is not None]
        peaks[key] = max(values) if values else None
    return {'hardware': config.get('benchmark_hardware'), 'runner_timings': config.get('run_timings', {}),
            'phase_seconds': phase_seconds, 'two_phase_seconds': total,
            'fresh_papers': len(fresh), 'reused_papers': len(records) - len(fresh),
            'fresh_table_regions': table_count, 'sum_predict_seconds': predicted,
            'mean_predict_seconds_per_region': predicted / table_count if table_count else None,
            'resources': peaks, 'environment': config.get('environment_report'),
            'model_precision_by_batch': [r.get('model_runtime') for r in diagnostics],
            't4_reference': reference, 'same_source_pdfs': input_match,
            'same_ocr_settings': settings_match, 'timing_comparison_eligible': comparable,
            'two_phase_speedup_vs_t4': reference['two_phase_seconds'] / total if comparable and total else None,
            'predict_speedup_vs_t4': reference['sum_predict_seconds'] / predicted if comparable and predicted else None,
            'comparison_note': '仅在同一15篇PDF、同参数、98个区域、无复用且全部成功时计算速度比；单次观测含环境波动。跨GPU可能采用不同CUDA构建与默认精度，速度比是整体配置比较，结果准确性仍需复核。',
            'source_accuracy_verified': False, 'analysis_ready': False}
