import './register-typescript.mjs';

import assert from 'node:assert/strict';
import { test } from 'node:test';

const { expertTaskNavigationItems } = await import('@/lib/expert-task-navigation');
const { EXPERT_COPY } = await import('@/config/expert');

function task(score, maxScore, approved = true, analysis = {}) {
  return { id: String(score), approved, analysis: { score, maxScore, ...analysis } };
}

test('only confirmed grades color task navigation, including zero and partial credit', () => {
  const items = expertTaskNavigationItems([
    task(0, 3),
    task(2, 3),
    task(3, 3),
    task(0, 3, false),
    task(3, 3, false),
  ]);
  assert.deepEqual(
    items.map((item) => item.status),
    ['incorrect', 'partial', 'correct', 'unverified', 'unverified'],
  );
  assert.deepEqual(
    items.map((item) => item.score),
    ['0/3', '2/3', '3/3', null, null],
  );
  assert.equal(items[0].ariaLabel, `Задача 1 из 5, ${EXPERT_COPY.approvedTask}, 0 из 3 баллов`);
  assert.match(items[3].ariaLabel, /Ждёт проверки/);
  assert.doesNotMatch(items[3].ariaLabel, /баллов/);
});

test('missing, stale or invalid grades remain neutral instead of looking like a zero', () => {
  const items = expertTaskNavigationItems([
    task(0, 0),
    task(-1, 3),
    task(4, 3),
    task(NaN, 3),
    task(3, 3, true, { hasGrade: false }),
    task(3, 3, true, { gradeStale: true }),
  ]);
  assert.ok(items.every((item) => item.status === 'unverified' && item.score === null));
});

test('findings open mapped photos, reverse links center steps and pins survive navigation', async () => {
  const { hookHarness, moduleLoader } = await import('./helpers/hook-harness.mjs');
  const harness = hookHarness();
  const pane = {
    scrollTop: 0,
    scrollHeight: 1500,
    clientHeight: 500,
    getBoundingClientRect: () => ({ top: 100, bottom: 600 }),
    scrollTo: ({ top }) => {
      pane.scrollTop = top;
    },
    querySelectorAll: () => [step],
  };
  let height = 100;
  const step = {
    dataset: { expertBlock: 's1' },
    closest: () => pane,
    getBoundingClientRect: () => ({ top: 800, bottom: 800 + height, height }),
  };
  const keys = new EventTarget();
  const load = moduleLoader(
    { react: { ...harness.react, useLayoutEffect: harness.react.useEffect } },
    {
      document: {
        querySelector: (selector) => (selector === '[data-expert-document]' ? pane : null),
        querySelectorAll: () => [step],
      },
      getComputedStyle: () => ({ overflowY: 'auto' }),
      window: Object.assign(keys, { matchMedia: () => ({ matches: true }), scrollTo() {} }),
    },
  );
  const { useGridUi } = load('@/hooks/use-grid-ui');
  const selectedTask = { id: 't', blocks: [{ id: 's1' }], sourceImage: '/photo', evidence: {} };
  const render = () => harness.render(() => useGridUi({ selectedTask, view: 'review' }));
  render().setEditingBlockId('s1');
  assert.equal(render().selection.id, null);
  render().setEditingBlockId(null);
  render().revealBlock('s1');
  assert.equal(render().sourceOpen, false);
  selectedTask.evidence.s1 = { boxes: [{}] };
  render().revealBlock('s1');
  assert.equal(render().sourceOpen, true);
  pane.scrollTop = 0;
  render().revealBlock('s1', true);
  render().selectFromText(null);
  assert.equal(render().selection.id, 's1');
  assert.equal(render().selectedBlockId, null);
  assert.equal(pane.scrollTop, 500);
  pane.scrollTop = 0;
  height = 600;
  render().togglePin('s2');
  render().revealBlock('s1', true);
  assert.equal(pane.scrollTop, 688);
  assert.equal(render().selection.id, 's2');
  keys.dispatchEvent(Object.assign(new Event('keydown'), { key: 'Escape' }));
  assert.equal(render().selection.id, null);
  harness.unmount();
});
