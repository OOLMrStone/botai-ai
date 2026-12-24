import { useId, useLayoutEffect, useRef } from 'react';
import { Eye, EyeClosed } from 'lucide-react';
import { Button } from '@/components/ui/button';
import type { PhotoBox } from '@/config/expert';
import { focusSpread } from '@/lib/step-photos';
import { cn } from '@/lib/utils';

export function PhotoFocusButton({
  active,
  onToggle,
  step,
}: {
  active: boolean;
  onToggle: () => void;
  step?: string;
}) {
  const action = active ? 'Показать всё фото' : step ? 'Закрепить подсветку' : 'Подсветить шаг';
  const Icon = active ? EyeClosed : Eye;
  return (
    <Button
      type="button"
      variant="ghost"
      size="icon-compact"
      data-focus-eye=""
      aria-pressed={active}
      aria-label={step ? 'Подсветка шага ' + step : 'Подсветка шага на фото'}
      title={action}
      onClick={onToggle}
      className={cn('text-muted-foreground', active && 'bg-muted text-foreground')}
    >
      <Icon aria-hidden="true" />
    </Button>
  );
}

// A soft aperture, with gently bowed sides. Keep the ends round on a short
// equation without cutting the corners off a large drawing.
function aperture({ x, y, width, height }: PhotoBox) {
  const rx = Math.min(width * 0.32, 0.106);
  const ry = Math.min(height * 0.41, 0.075);
  const l = x - 0.012,
    t = y - 0.009;
  const r = x + width + 0.012,
    b = y + height + 0.009;
  const cx = x + width / 2,
    cy = y + height / 2;
  return [
    `M${l + rx} ${t}`,
    `Q${cx} ${t - ry * 0.55} ${r - rx} ${t}`,
    `Q${r} ${t} ${r} ${t + ry}`,
    `Q${r + rx * 0.3} ${cy} ${r} ${b - ry}`,
    `Q${r} ${b} ${r - rx} ${b}`,
    `Q${cx} ${b + ry * 0.48} ${l + rx} ${b}`,
    `Q${l} ${b} ${l} ${b - ry}`,
    `Q${l - rx * 0.24} ${cy} ${l} ${t + ry}`,
    `Q${l} ${t} ${l + rx} ${t}Z`,
  ].join(' ');
}

export function PhotoFocus({
  active,
  boxes,
  transient = false,
  revision,
}: {
  active: boolean;
  boxes: PhotoBox[];
  transient?: boolean;
  revision?: number;
}) {
  const id = useId();
  const layer = useRef<HTMLDivElement>(null);
  const previous = useRef<string | null>(null);
  const contours = active ? boxes.map(aperture) : [];
  const spread = focusSpread(boxes);
  const shape = contours.join(' ');
  useLayoutEffect(() => {
    const node = layer.current;
    if (!node) return;
    if (!active && previous.current === null) return;
    const reduced = window.matchMedia('(prefers-reduced-motion: reduce)').matches;
    const opacity = Number(getComputedStyle(node).opacity);
    const old = node.querySelector('[data-focus-previous]')!;
    const transfer = !reduced && opacity > 0.1 && previous.current !== shape;
    node.getAnimations({ subtree: true }).forEach((a) => a.cancel());
    if (!active) {
      // Keep the last shape in place until the surrounding paper has returned.
      old.setAttribute('d', previous.current ?? '');
      if (!reduced && opacity > 0) {
        old.animate([{ opacity: 1 }, { opacity: 1 }], { duration: 200 });
        node.animate([{ opacity }, { opacity: 0 }], { duration: 190, easing: 'ease-out' });
      }
      previous.current = null;
      return;
    }
    // Leave the spread in place during release, even after boxes are cleared.
    node
      .querySelector('[data-focus-spread]')!
      .setAttribute('stdDeviation', spread.x + ' ' + spread.y);
    old.setAttribute('d', transfer ? (previous.current ?? '') : '');
    previous.current = shape;
    const ease = 'cubic-bezier(.2,.72,.26,1)';
    if (reduced) {
      node.animate([{ opacity: 1 }, { opacity: 1 }], {
        duration: 1250,
        fill: transient ? 'none' : 'forwards',
      });
      return;
    }

    // Settle onto the writing once. Repeating the same selection only
    // extends the exposure, so the aperture never pulses under the reader.
    if (transfer) old.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 135, easing: ease });
    if (transfer || opacity < 0.1) {
      node.querySelectorAll('[data-focus-shape]').forEach((part) => {
        part.animate(
          [
            { opacity: transfer ? 0.45 : 1, transform: 'scale(1.055,1.22)' },
            { opacity: 1, transform: 'none' },
          ],
          { duration: transfer ? 115 : 155, easing: ease },
        );
      });
    }
    if (!transient) {
      node.animate([{ opacity }, { opacity: 1 }], {
        duration: 110,
        easing: ease,
        fill: 'forwards',
      });
      return;
    }
    node.animate(
      [
        { opacity, easing: ease },
        { opacity: 1, offset: 0.06, easing: 'ease-out' },
        { opacity: 0.9, offset: 0.34, easing: 'cubic-bezier(.32,.08,.28,1)' },
        { opacity: 0 },
      ],
      { duration: 1950 },
    );
  }, [active, shape, transient, revision, spread.x, spread.y]);

  return (
    <div
      ref={layer}
      aria-hidden="true"
      data-photo-focus={active ? 'on' : undefined}
      data-region={active && transient ? '' : undefined}
      className="pointer-events-none absolute inset-0"
      style={{
        opacity: 0,
        maskImage: 'url("#' + id + '")',
        background:
          'radial-gradient(ellipse at 50% 45%, color-mix(in srgb, var(--palette-ink) 34%, transparent), color-mix(in srgb, var(--palette-ink) 49%, transparent))',
        backdropFilter: 'blur(1px) saturate(.72)',
      }}
    >
      <svg width="0" height="0" className="absolute">
        <defs>
          <filter
            id={id + '-soft'}
            filterUnits="userSpaceOnUse"
            x="-.2"
            y="-.2"
            width="1.4"
            height="1.4"
          >
            {/* Smooth the whole silhouette, then restore definition at the edges. */}
            <feGaussianBlur data-focus-spread="" result="silhouette" />
            <feGaussianBlur in="SourceGraphic" stdDeviation=".021 .015" result="core" />
            <feComposite in="silhouette" in2="core" operator="arithmetic" k2=".74" k3=".36" />
            <feComponentTransfer>
              <feFuncA type="linear" slope="1.58" intercept="-.35" />
            </feComponentTransfer>
          </filter>
          <mask id={id} maskContentUnits="objectBoundingBox">
            <rect width="1" height="1" fill="white" />
            <g filter={'url(#' + id + '-soft)'} fill="black">
              <path data-focus-previous="" opacity="0" />
              {contours.map((d, i) => (
                <path
                  key={i}
                  data-focus-shape=""
                  d={d}
                  style={{ transformBox: 'fill-box', transformOrigin: 'center' }}
                />
              ))}
            </g>
          </mask>
        </defs>
      </svg>
    </div>
  );
}
