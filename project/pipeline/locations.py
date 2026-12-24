"""Optional per-step navigation after OCR. Never used as grading evidence."""
import asyncio
from collections import Counter
from io import BytesIO
import json
import logging

from PIL import Image, ImageDraw, ImageFont

from pipeline.common.helpers.images.safe import SafeImage
from pipeline.common.helpers.validation.json import MAX_RESPONSE_BYTES, parse_response
from pipeline.common.helpers.system.observed_provider import ObservedProvider
from pipeline.files import instruction

SCALE = 1000
MAX_BOXES = 32


def _inside_chart(photo):
    with Image.open(BytesIO(photo.data)) as image:
        scale = min(1800 / max(image.size), max(1, 1050 / min(image.size)))
        w, h = (max(1, round(edge * scale)) for edge in image.size)
        paper = image.convert('RGB').resize((w, h))
    pen = ImageDraw.Draw(paper, 'RGBA')
    font = ImageFont.load_default(size=17)
    for tick in range(50, SCALE, 50):
        x, y = round(w * tick / SCALE), round(h * tick / SCALE)
        color = (0, 90, 255, 90 if tick % 100 == 0 else 40)
        pen.line((0, y, w, y), fill=color, width=2)
        pen.line((x, 0, x, h), fill=color, width=2)
        for pos in [(x, 12), (x, h-12), (20, y), (w-20, y)]:
            pen.text(pos, str(tick), anchor='mm', font=font, fill='#0054BB',
                     stroke_width=1, stroke_fill='#ffffff')
    output = BytesIO()
    paper.save(output, 'PNG')
    return SafeImage(output.getvalue(), 'image/png')


def _region_schema(keys, pages):
    boxes = dict(type='array', minItems=1, maxItems=MAX_BOXES, items=dict(
        type='array', minItems=5, maxItems=5,
        prefixItems=[dict(type='integer', minimum=1, maximum=pages)],
        items=dict(type='integer', minimum=0, maximum=SCALE)))
    return dict(type='object', properties={key: boxes for key in keys},
                required=list(keys), additionalProperties=False)


def _boxes(rows, pages):
    if type(rows) is not list or not 1 <= len(rows) <= MAX_BOXES:
        return []
    valid = []
    for row in rows:
        if (type(row) is not list or len(row) != 5 or any(type(n) is not int for n in row)
                or not 1 <= row[0] <= pages or not 0 <= row[1] < row[3] <= SCALE
                or not 0 <= row[2] < row[4] <= SCALE or (valid and row[0] < valid[-1][0])):
            return []
        valid.append(tuple(row))
    return valid


def _regions(rows, lines):
    kind = 'figure' if any('[рисунок' in line.lower() for line in lines) else 'text'
    return [{'page': page, 'bbox': bbox, 'kind': kind} for page, *bbox in rows]


def parse_locations(message, lines, pages):
    if type(message) is not dict or message.get('tool_calls') or message.get('refusal'):
        return []
    text = message.get('content')
    if type(text) is not str or len(text.encode()) > MAX_RESPONSE_BYTES:
        return []
    value = parse_response(text)
    if not value.keys() <= lines.keys():
        return []
    boxes = [_boxes(value.get(key), pages) for key in lines]
    counts = Counter(box for group in boxes for box in group)
    return [_regions(rows, group) if all(counts[row] == 1 for row in rows) else []
            for group, rows in zip(lines.values(), boxes, strict=True)]


async def locate_steps(provider, images, steps):
    """One fresh context for all steps. Do not send grading, prior messages or margins."""
    lines = {str(i): step['lines'] for i, step in enumerate(steps, 1)}
    content = [{'type': 'text', 'text': json.dumps(lines, ensure_ascii=False)}]
    for image in images:
        chart = await asyncio.to_thread(_inside_chart, image)
        content.append(chart.part())
    options = {}
    if provider.supports_json_schema:
        options = dict(response_schema=_region_schema(lines, len(images)), max_output_tokens=2500)
    message = await provider.chat([
        {'role': 'system', 'content': instruction('locations.md') + f'\nНомера фото от 1 до {len(images)}.'},
        {'role': 'user', 'content': content}], think=False, **options)
    return parse_locations(message, lines, len(images))


def fill_missing(rows, steps, reading, pages):
    """Layout covers each frozen line exactly once in order. Never guess a step by text."""
    result = rows or [[] for _ in steps]
    if not reading or [line['text'] for line in reading] != [s for step in steps for s in step['lines']]:
        return result
    occupied = {(r['page'], *r['bbox']) for group in result for r in group}
    candidates = {}
    offset = 0
    for i, step in enumerate(steps):
        group = reading[offset:offset + len(step['lines'])]
        offset += len(group)
        if not result[i]:
            regions = _boxes([line.get('region') for line in group], pages)
            candidates[i] = dict.fromkeys(regions)
    counts = Counter(box for group in candidates.values() for box in group)
    for i, group in candidates.items():
        if all(box not in occupied and counts[box] == 1 for box in group):
            result[i] = _regions(group, steps[i]['lines'])
    return result


async def attach_navigation(provider, trace, images, steps, reading, budget):
    """Use only the remaining call and time allowance after the result is final."""
    rows = []
    deadline = getattr(trace, 'deadline', None)
    seconds = 45 if deadline is None else min(45, deadline - asyncio.get_running_loop().time() - 2)
    if budget.used < budget.maximum and seconds > 0 and images and steps:
        budget.consume()
        trace.step_context = {'phase': 'navigation', 'step': 'navigation', 'attempt': 1}
        try:
            async with asyncio.timeout(seconds):
                rows = await locate_steps(ObservedProvider(provider, trace, 'navigation'), images, steps)
        except Exception as exc:
            # A failed optional call cannot invalidate a grade. Cancellation propagates.
            logging.getLogger(__name__).warning('Navigation unavailable: %s', type(exc).__name__)
        finally:
            trace.step_context = {}
    rows = fill_missing(rows, steps, reading, len(images))
    trace.navigation = rows if any(rows) else []
