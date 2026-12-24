import { ExpertPhotoViewer } from '@/components/expert/ExpertPhotoViewer';
import type { ExpertTask, PhotoEvidence } from '@/config/expert';
import { EXPERT_UI_COPY } from '@/config/expert-ui';
import { layout } from '@/config/layout';

export function ExpertSourcePane({
  task,
  onClose,
  evidence,
  selection,
  onLocate,
  initialScale,
  rememberScale,
}: {
  task: Pick<ExpertTask, 'sourceImages' | 'sourceImage'>;
  onClose?: () => void;
  evidence?: PhotoEvidence;
  initialScale?: number;
  rememberScale?: (scale: number) => void;
  selection: { id: string | null; revision: number; fromPhoto?: boolean; pinned?: boolean };
  onLocate?: (id: string) => void;
}) {
  const styles = layout.expertSource;

  return (
    <section className={styles.pane} aria-label={EXPERT_UI_COPY.sourceOriginal}>
      <div className={styles.paneBody}>
        <ExpertPhotoViewer
          initialScale={initialScale}
          rememberScale={rememberScale}
          evidence={evidence}
          onLocate={onLocate}
          focused={selection.pinned || undefined}
          fromPhoto={selection.fromPhoto}
          boxes={selection.id ? evidence?.[selection.id]?.boxes : undefined}
          revision={selection.id ? selection.revision : 0}
          task={task}
          variant="pane"
          onCollapse={onClose}
        />
      </div>
    </section>
  );
}
