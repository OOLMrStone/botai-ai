import type { ExpertCanonicalDocument } from '@/lib/api/expert-types';
import type { PhotoBox, PhotoEvidence } from '@/config/expert';

// Limit the blur of the union to a third of its smallest fragment on each
// axis, so an isolated label stays bright next to a much larger drawing.
export function focusSpread(boxes: PhotoBox[]) {
  return {
    x: Math.min(0.094, ...boxes.map((b) => b.width / 3)),
    y: Math.min(0.068, ...boxes.map((b) => b.height / 3)),
  };
}

// Display margin only. The model and reverse navigation use the original boxes.
export function photoFocusBox(box: PhotoBox, aspect = 1): PhotoBox {
  if (!box.automatic) return box;
  const top = Math.max(50, Math.min(100, Math.round(40 * aspect))) / 1000;
  const bottom = Math.max(50, Math.min(110, Math.round(45 * aspect))) / 1000;
  const x = Math.max(0, box.x - 0.11);
  const y = Math.max(0, box.y - top);
  return {
    ...box,
    x,
    y,
    width: Math.min(1, box.x + box.width + 0.2) - x,
    height: Math.min(1, box.y + box.height + bottom) - y,
  };
}

// Keep coordinates outside the editable OCR. A revision must never move a reference
// onto another line or page merely because the teacher inserted a line break.
export function photoBoxes(doc: ExpertCanonicalDocument) {
  const result: PhotoEvidence = Object.create(null);
  for (const block of doc.ocr?.blocks ?? []) {
    const boxes: PhotoBox[] = [];
    for (const { image_id, bbox, kind } of block.sources ?? []) {
      if (!bbox || !doc.solution_image_ids?.includes(image_id)) continue;
      const { x, y, width, height } = bbox;
      if (
        [x, y, width, height].every(Number.isFinite) &&
        x >= 0 &&
        y >= 0 &&
        width > 0 &&
        height > 0 &&
        x + width <= 1.000001 &&
        y + height <= 1.000001
      )
        boxes.push({ figure: kind === 'figure', imageId: image_id, x, y, width, height });
    }
    boxes.sort((a, b) => Number(b.figure) - Number(a.figure));
    if (boxes.length) result[block.id] = { boxes };
  }
  return result;
}

export function stepAt(
  evidence: PhotoEvidence,
  imageId: string,
  x: number,
  y: number,
  width = 1,
  height = 1,
) {
  const hits: { id: string; box: PhotoBox }[] = [];
  let nearby: string | undefined;
  let gap = Infinity;
  for (const [id, { boxes }] of Object.entries(evidence)) {
    for (const box of boxes) {
      if (box.imageId !== imageId) continue;
      const dx = Math.max(0, box.x - x, x - (box.x + box.width));
      const dy = Math.max(0, box.y - y, y - (box.y + box.height));
      if (!dx && !dy) {
        hits.push({ id, box });
      } else if (!hits.length && box.automatic && dx <= 0.04 && dy <= 0.01) {
        // Allow more room at line ends than between adjacent lines.
        const distance = Math.hypot(dx * width, dy * height);
        if (distance < gap) {
          gap = distance;
          nearby = id;
        }
      }
    }
  }
  if (!hits.length) return nearby;
  if (hits.length === 1) return hits[0].id;

  // If two automatic boxes are effectively copies, their centers provide
  // no useful distinction. Split the common area in reading order.
  if (hits.length === 2 && hits[0].id !== hits[1].id) {
    const [a, b] = hits.map((hit) => hit.box);
    const left = Math.max(a.x, b.x);
    const right = Math.min(a.x + a.width, b.x + b.width);
    const top = Math.max(a.y, b.y);
    const bottom = Math.min(a.y + a.height, b.y + b.height);
    const shared = (right - left) * (bottom - top);
    if (
      a.automatic &&
      b.automatic &&
      shared >= 0.97 * Math.max(a.width * a.height, b.width * b.height)
    ) {
      return hits[y < (top + bottom) / 2 ? 0 : 1].id;
    }
  }

  // Compare individual centers in screen pixels. Keep document order on exact ties.
  let best = hits[0];
  let nearest = Infinity;
  for (const hit of hits) {
    const { box } = hit;
    const dx = (x - (box.x + box.width / 2)) * width;
    const dy = (y - (box.y + box.height / 2)) * height;
    const distance = dx * dx + dy * dy;
    if (distance < nearest) {
      nearest = distance;
      best = hit;
    }
  }
  return best.id;
}
