"""Interpret sampled crop independently of prose describing its rotation."""
import re

TARGET = re.compile(r'\b(wheat|maize|corn|rice|barley|oats?|soybeans?|sorghum|millets?|rye|triticale|peas?|common beans?|faba beans?|chickpeas?|lentils?|cowpeas?|mung beans?|pigeon peas?)\b',re.I)
NON_TARGET = re.compile(r'\b(peanut|groundnut|cotton|rapeseed|canola|sugar\s*beet|alfalfa|pasture|grass|native vegetation)\b',re.I)

def sampled_crop(text):
    text=str(text or '').strip()
    # Explicit "sampled crop / ... rotation" retains only its sampled prefix.
    if re.search(r'\brotation\b',text,re.I):
        prefix=re.split(r'\s+/\s+|\s+(?:in|under|from)\s+(?:a\s+)?',text,maxsplit=1,flags=re.I)[0]
        if prefix!=text: return prefix.strip(),False
        return text,True
    return text,False

def eligibility(grid):
    crop,ambiguous=sampled_crop(grid.get('crop_name'))
    phase=str(grid.get('crop_phase') or '')
    targets=set(m.group().lower() for m in TARGET.finditer(crop))
    excluded=set(m.group().lower() for m in NON_TARGET.finditer(crop))
    phase_bad=bool(NON_TARGET.search(phase))
    scope=grid.get('crop_scope')
    conflict=ambiguous or bool(targets and excluded) or phase_bad and bool(targets)
    conflict |= scope=='target' and bool(excluded) or scope=='non_target' and bool(targets)
    if conflict:return 'conflict'
    if scope=='non_target' or excluded or phase_bad:return 'non_target'
    return scope or 'unclear'
