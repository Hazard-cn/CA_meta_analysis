from collections import Counter
import math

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
