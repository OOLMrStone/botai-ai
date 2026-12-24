'use client';

import { useLayoutEffect, useMemo, useRef, useState } from 'react';
import { photoFocusBox, stepAt } from '@/lib/step-photos';
import type { PhotoBox, PhotoEvidence } from '@/config/expert';
import Image from 'next/image';
import { ExpertSourceToolbar } from '@/components/expert/ExpertSourceToolbar';
import { PhotoFocus } from '@/components/expert/PhotoFocus';
import { Button } from '@/components/ui/button';
import { EXPERT_COPY, type ExpertTask } from '@/config/expert';
import { EXPERT_UI_COPY as COPY } from '@/config/expert-ui';
import { layout } from '@/config/layout';
import { useExpertPhotoViewer } from '@/hooks/use-expert-photo-viewer';
import { preventGestureContextMenu } from '@/lib/gesture-surface';
import { cn } from '@/lib/utils';

export function ExpertPhotoViewer({
  task,
  variant = 'dialog',
  onCollapse,
  boxes: originalBoxes,
  evidence,
  onLocate,
  revision,
  fromPhoto,
  focused,
  focusControl,
  initialScale,
  rememberScale,
}: {
  task: Pick<ExpertTask, 'sourceImages' | 'sourceImage'>;
  variant?: 'dialog' | 'compare' | 'pane';
  onCollapse?: () => void;
  boxes?: PhotoBox[];
  evidence?: PhotoEvidence;
  onLocate?: (id: string) => void;
  revision?: number;
  fromPhoto?: boolean;
  focused?: boolean;
  focusControl?: React.ReactNode;
  initialScale?: number;
  rememberScale?: (scale: number) => void;
}) {
  const continuous = variant !== 'dialog';
  const [ratios, setRatios] = useState<Record<string, number>>({});
  const boxes = useMemo(
    () => originalBoxes?.map((box) => photoFocusBox(box, ratios[box.imageId])),
    [originalBoxes, ratios],
  );
  const viewer = useExpertPhotoViewer(task, false, continuous, initialScale, rememberScale);
  const {
    photo: selectedPhoto,
    surfaceRef,
    viewportRef,
    imageStyle,
    imageLoaded,
    canZoomOut,
    startPan,
    pan,
    stopPan,
    failed,
    fail,
    retry,
  } = viewer;
  const styles = layout.expert;
  const { setSelectedId } = viewer;
  const press = useRef<{ pointer: number; x: number; y: number; sheet: HTMLElement } | null>(null);
  const canLocate = !!onLocate;
  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    if (!canLocate || !viewport) return;
    let width = viewport.clientWidth;
    const observer = new ResizeObserver(() => {
      const next = viewport.clientWidth;
      if (width && next && width !== next) {
        // Keep the reading position even when the teacher has scrolled past the selection.
        const center = viewport.clientHeight / 2;
        // The browser can clamp offsets before delivering a resize notification.
        const shrinking = next < width;
        const atBottom = viewport.scrollTop + viewport.clientHeight >= viewport.scrollHeight - 1;
        const atRight = viewport.scrollLeft + next >= viewport.scrollWidth - 1;
        if (viewport.scrollTop > 0 && !(shrinking && atBottom))
          viewport.scrollTop = ((viewport.scrollTop + center) * next) / width - center;
        if (!(shrinking && atRight)) viewport.scrollLeft *= next / width;
      }
      width = next;
    });
    observer.observe(viewport);
    return () => observer.disconnect();
  }, [viewportRef, canLocate]);
  const revealedTop = useRef<number | null>(null);
  const pulse = focused === undefined;
  useLayoutEffect(() => {
    const viewport = viewportRef.current;
    if (!viewport || !continuous || !boxes?.length) return;
    const target = boxes[0].imageId;
    const rows = boxes.filter((b) => b.imageId === target);
    const sheets = Array.from(viewport.querySelectorAll<HTMLElement>('[data-sheet]'));
    const sheet = sheets.find((el) => el.dataset.sheet === target);
    if (!sheet) return;
    const controller = new AbortController();
    const images = Array.from(viewport.querySelectorAll('img')).slice(0, sheets.indexOf(sheet) + 1);
    const reveal = () => {
      if (images.some((img) => !img.complete)) return;
      const frame = viewport.getBoundingClientRect(),
        rect = sheet.getBoundingClientRect();
      const first = rows[0];
      const top = Math.min(...rows.map((b) => b.y));
      const bottom = Math.max(...rows.map((b) => b.y + b.height));
      const left = Math.min(...rows.map((b) => b.x));
      const right = Math.max(...rows.map((b) => b.x + b.width));
      // Figures sort first. Keep the whole step in view whenever it fits.
      const focus =
        first.figure &&
        ((bottom - top) * rect.height > frame.height - 36 ||
          (right - left) * rect.width > frame.width);
      const y = focus ? first.y : top;
      const height = focus ? first.height : bottom - top;
      const centerX = focus ? first.x + first.width / 2 : (left + right) / 2;
      if (
        !fromPhoto &&
        (rect.top + y * rect.height < frame.top ||
          rect.top + (y + height) * rect.height > frame.bottom)
      )
        viewport.scrollTop +=
          rect.top -
          frame.top +
          Math.min((y + height / 2) * rect.height - frame.height / 2, y * rect.height - 18);
      if (
        !fromPhoto &&
        (rect.left + left * rect.width < frame.left || rect.left + right * rect.width > frame.right)
      )
        viewport.scrollLeft += rect.left - frame.left + centerX * rect.width - frame.width / 2;
      // Near the end of the document the next sheet can share the viewport.
      // Keep the targeted sheet active until the teacher moves vertically.
      revealedTop.current = viewport.scrollTop;
      if (!fromPhoto) setSelectedId(target);
    };
    for (const image of images)
      if (!image.complete)
        for (const event of ['load', 'error']) {
          image.addEventListener(event, reveal, { signal: controller.signal });
        }
    reveal();
    return () => controller.abort();
  }, [boxes, revision, continuous, viewportRef, setSelectedId, imageStyle.width, pulse, fromPhoto]);

  if (!selectedPhoto) return <p className={styles.sourceMissing}>{EXPERT_COPY.noSource}</p>;

  return (
    <div
      ref={surfaceRef}
      className={cn(
        styles.photoViewer,
        layout.gestureSurface,
        variant === 'compare' && styles.photoViewerCompare,
      )}
      onContextMenu={preventGestureContextMenu}
    >
      <ExpertSourceToolbar
        focusControl={focusControl}
        locationHint={revision && !boxes?.length ? COPY.sourceLocationMissing : undefined}
        viewer={viewer}
        inPane={variant === 'pane'}
        onCollapse={onCollapse}
      />
      <div
        ref={viewportRef}
        tabIndex={0}
        aria-label={COPY.sourceOriginal}
        className={cn(
          styles.photoViewerViewport,
          canLocate && '[overflow-anchor:none]',
          layout.expertSource.viewportFocus,
          variant === 'pane' && layout.expertSource.paneViewport,
          canZoomOut && styles.photoViewerPannable,
        )}
        onScroll={
          continuous && viewer.photos.length > 1
            ? (event) => {
                if (event.currentTarget.scrollTop === revealedTop.current) return;
                revealedTop.current = null;
                const frame = event.currentTarget.getBoundingClientRect();
                const sheets = event.currentTarget.querySelectorAll<HTMLElement>('[data-sheet]');
                const { scrollTop, scrollHeight, clientHeight } = event.currentTarget;
                const current =
                  scrollTop > 0 && scrollTop + clientHeight >= scrollHeight - 1
                    ? sheets.length - 1
                    : Array.from(sheets).findIndex(
                        (s) => s.getBoundingClientRect().bottom >= frame.top + frame.height / 2,
                      );
                if (current !== -1) setSelectedId(viewer.photos[current].id);
              }
            : undefined
        }
        onPointerDown={(event) => {
          const sheet =
            event.target instanceof HTMLImageElement &&
            event.target.closest<HTMLElement>('[data-sheet]');
          press.current =
            sheet && onLocate && event.isPrimary && event.button === 0
              ? { sheet, pointer: event.pointerId, x: event.clientX, y: event.clientY }
              : null;
          startPan(event);
        }}
        onPointerMove={(event) => {
          const tap = press.current;
          if (tap && Math.hypot(event.clientX - tap.x, event.clientY - tap.y) > 5)
            press.current = null;
          pan(event);
        }}
        onPointerUp={(event) => {
          stopPan(event);
          const tap = press.current;
          press.current = null;
          if (
            !tap ||
            !evidence ||
            tap.pointer !== event.pointerId ||
            Math.hypot(event.clientX - tap.x, event.clientY - tap.y) > 5
          )
            return;
          const rect = tap.sheet.getBoundingClientRect();
          const id = stepAt(
            evidence,
            tap.sheet.dataset.sheet!,
            (event.clientX - rect.left) / rect.width,
            (event.clientY - rect.top) / rect.height,
            rect.width,
            rect.height,
          );
          if (id) onLocate?.(id);
        }}
        onPointerCancel={(event) => {
          press.current = null;
          stopPan(event);
        }}
      >
        {continuous ? (
          <div className="grid gap-3" style={{ width: imageStyle.width }}>
            {viewer.photos.map((page, index) => (
              <div key={page.id} data-sheet={page.id} className={layout.expert.photoSheet}>
                <Image
                  src={page.url}
                  onLoad={({ currentTarget: img }) => {
                    if (!img.naturalHeight) return;
                    const ratio = img.naturalWidth / img.naturalHeight;
                    setRatios((prev) =>
                      prev[page.id] === ratio ? prev : { ...prev, [page.id]: ratio },
                    );
                  }}
                  width={1200}
                  height={1600}
                  loading="eager"
                  unoptimized
                  draggable={false}
                  alt={page.name || COPY.sourceAlt}
                  className={cn(
                    'block h-auto w-full',
                    onLocate && evidence && !canZoomOut && 'cursor-pointer',
                  )}
                  onError={(event) => {
                    event.currentTarget.hidden = true;
                    event.currentTarget.nextElementSibling?.removeAttribute('hidden');
                  }}
                />
                <div hidden role="alert" className={styles.photoViewerError}>
                  {COPY.sourceUnavailable} · {index + 1}
                  <Button
                    variant="outline"
                    size="compact"
                    onClick={(event) => {
                      const parent = event.currentTarget.parentElement!;
                      const img = parent.previousElementSibling as HTMLImageElement;
                      parent.hidden = true;
                      img.hidden = false;
                      img.src = page.url;
                    }}
                  >
                    {EXPERT_COPY.retry}
                  </Button>
                </div>
                <PhotoFocus
                  active={focused !== false && !!boxes?.length}
                  revision={revision}
                  transient={pulse}
                  boxes={boxes?.filter((b) => b.imageId === page.id) ?? []}
                />
              </div>
            ))}
          </div>
        ) : failed ? (
          <div className={styles.photoViewerError} role="status">
            <p>{COPY.sourceUnavailable}</p>
            <Button variant="outline" size="compact" onClick={retry}>
              {EXPERT_COPY.retry}
            </Button>
          </div>
        ) : (
          <div className={styles.photoViewerCanvas} style={imageStyle}>
            <Image
              key={selectedPhoto.id}
              src={selectedPhoto.url}
              alt={selectedPhoto.name || COPY.sourceAlt}
              fill
              unoptimized
              draggable={false}
              className={styles.photoImage}
              onLoad={imageLoaded}
              onError={fail}
            />
          </div>
        )}
      </div>
    </div>
  );
}
