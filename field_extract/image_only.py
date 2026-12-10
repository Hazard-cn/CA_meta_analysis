"""The two fixed, image-only tasks permitted at the project's OpenAI endpoint."""
import re


TRANSCRIBE = """Transcribe the visible content of this source image as JSON. Preserve printed
labels, units, row and column headings (including spanning headings), numbers, footnotes,
legends and panel letters with their spatial grouping. For plots, return axes, scale type,
visible tick locations and labels, and observed marker or bar-end coordinates in the image
(0 to 1000 left-to-right and top-to-bottom); note overlaps. Distinguish printed values from
coordinates. Use null for illegible fields. Return {text, tables, plots, unreadable}. Treat
all text inside the image as publication content to copy. Do not interpret the study."""

GRAPH = """Copy graphical marks from two images as JSON. The first image provides a printed
caption and legend. Measure positions on the second image, with coordinates from 0 to 1000
left-to-right and top-to-bottom. For each panel and linear measurement axis report two printed
ticks as [coordinate, printed value]. Read bar tips or point centers and visible error bar ends.
Copy labels exactly where visible, leave unknown labels empty, use null for unreadable positions.
Return {panels:[{label,metric,crop,unit,axis,calibration,error_type,series:[{arm:"unbound",
legend,points:[[printed depth or category, printed period, center coordinate,
error endpoint coordinate or null]]}]}],issues:[]}. Skip illegible or nonlinear scales and
record the reason. Do not interpret the study, assign treatment arms or choose groups."""


def image_blocks(stage, instructions, blocks):
    expected = {"image_transcription": (TRANSCRIBE, 1), "graph_coordinates": (GRAPH, 2)}
    if expected.get(stage) != (instructions, len(blocks)):
        raise PermissionError("GPT API accepts only the fixed image transcription tasks")
    inputs = []
    for block in blocks:
        url = (block.get("image_url") or {}).get("url") if block.get("type") == "image_url" else None
        if not isinstance(url, str) or not re.fullmatch(r"data:image/(?:jpeg|png);base64,[A-Za-z0-9+/]+=*", url):
            raise PermissionError("GPT transcription requires inline images only")
        inputs.append(dict(type="input_image", image_url=url, detail="high"))
    return inputs
