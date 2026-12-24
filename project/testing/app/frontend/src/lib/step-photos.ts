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
export function photoFocusBox(box: PhotoBox): PhotoBox {
  if (!box.automatic) return box;
  const margin = 50 / 1000;
  const x = Math.max(0, box.x - margin);
  const y = Math.max(0, box.y - margin);
  return {
    ...box,
    x,
    y,
    width: Math.min(1, box.x + box.width + margin) - x,
    height: Math.min(1, box.y + box.height + margin) - y,
  };
}

// Keep coordinates outside the editable OCR. A revision must never move a reference
// onto another line or page merely because the teacher inserted a line break.
export function photoBoxes(doc: ExpertCanonicalDocument) {
  const result: PhotoEvidence = Object.create(null);
  for (const block of doc.ocr?.blocks ?? []) {
    const boxes: PhotoBox[] = [];
    for (const { image_id, bbox, kind, automatic } of block.sources ?? []) {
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
        boxes.push({
          figure: kind === 'figure',
          ...(automatic === true && { automatic: true }),
          imageId: image_id,
          x,
          y,
          width,
          height,
        });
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
  // Compare only original hit boxes, in screen pixels. Keep document order on exact ties.
  let best: string | undefined;
  let nearest = Infinity;
  for (const [id, { boxes }] of Object.entries(evidence)) {
    for (const box of boxes) {
      if (
        box.imageId !== imageId ||
        x < box.x ||
        x > box.x + box.width ||
        y < box.y ||
        y > box.y + box.height
      )
        continue;
      const dx = (x - (box.x + box.width / 2)) * width;
      const dy = (y - (box.y + box.height / 2)) * height;
      const distance = dx * dx + dy * dy;
      if (distance < nearest) {
        nearest = distance;
        best = id;
      }
    }
  }
  return best;
}
