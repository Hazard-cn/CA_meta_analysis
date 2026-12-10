import re

def native_text_quality(text):
    invalid = sum((ord(c) < 32 and c not in '\n\r\t') or c == '\ufffd' for c in text)
    count = len(re.sub(r'\s', '', text))
    reasons = []
    if invalid > 10 and invalid / max(len(text), 1) > .03:
        reasons.append('invalid_text_encoding')
    if count < 80:
        reasons.append('sparse_native_text')
    return {'nonspace_characters': count, 'invalid_characters': invalid,
            'external_ocr_reasons': reasons, 'external_ocr_pending': bool(reasons)}
