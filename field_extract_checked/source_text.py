"""Prepare original evidence for text reasoning and save reusable, image-only readings."""
import base64
import json
import re

from field_extract.gpt_vision import complete_image
from field_extract.image_only import TRANSCRIBE
from field_extract.library import REPORT, digest, read_json, save
from field_extract.provider import complete, IncompleteAnswer


def visual_text(pid, url, cap):
    image_bytes = base64.b64decode(url.split(",", 1)[1], validate=True)
    sha = digest(image_bytes)
    cache = REPORT / "image_transcriptions" / pid / digest(TRANSCRIBE.encode()) / (sha + ".json")
    if cache.is_file():
        record = read_json(cache)
    else:
        raw = complete_image(pid, "image_transcription", TRANSCRIBE,
                             [{"type": "image_url", "image_url": {"url": url}}], cap)
        record = {"image_sha256": sha, "task": "image_transcription", "result": raw}
        save(cache, record)
    return json.dumps(record, ensure_ascii=False, separators=(",", ":"))


def needs_visual(native):
    # Short text on a scan and standalone figure/table headings need the original pixels.
    return len(native.strip()) < 220 or bool(re.search(
        r"(?im)^\s*(?:fig(?:ure)?\.?|table|tab\.)\s*[sA-Z]?\d+\b", native))


def reason(pid, stage, prompt, texts):
    body = "\n\n".join(texts)
    if not body.strip():
        raise ValueError("Empty original text evidence")
    instruction = (prompt + "\nYou receive only source text, native/OCR grids and labelled pixel "
        "transcriptions. No images are attached to your request. A visual transcription is fallible. "
        "Record incomplete coverage when a relevant source or scale is missing or unreadable. "
        "Never invent graphical values from narrative comparisons or order.")
    try:
        return complete(pid, "text_science_" + stage, instruction, body, 14000)
    except IncompleteAnswer:
        return complete(pid, "text_science_extended_" + stage, instruction, body, 24000)


def extraction_request(pid, stage, prompt, items, cap, *, read_pixels=False):
    texts = []
    for item in items:
        if item["type"] == "input_text":
            texts.append(item["text"])
        elif read_pixels:
            texts.append("Transcription of the preceding source image:\n" +
                         visual_text(pid, item["image_url"], cap))
    return reason(pid, stage, prompt, texts)


def reference_request(pid, stage, prompt, items, cap):
    texts = []
    for i, item in enumerate(items):
        if item["type"] == "text":
            texts.append(item["text"])
            continue
        # The independently built reference packet orders a physical page image immediately
        # before its own native text. Standalone or scanned images have no matching native text.
        nxt = items[i+1] if i+1 < len(items) else {}
        following = nxt.get("text", "")
        native = following.partition("\n")[2] if following.startswith("Searchable text, same ") else ""
        if needs_visual(native):
            texts.append("Pixel transcription for the preceding locator:\n" +
                         visual_text(pid, item["image_url"]["url"], cap))
        else:
            texts.append("Native-text reading for this page. Its bitmap was not transcribed.")
    return reason(pid, stage, prompt, texts)
