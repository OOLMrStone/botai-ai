import assert from 'node:assert/strict';
import { test } from 'node:test';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';
import katex from 'katex';
import { moduleLoader } from './helpers/hook-harness.mjs';

const load = moduleLoader({
  katex: { default: katex },
  '@/components/expert/ExpertSolutionBlock': {
    ExpertSolutionBlock: ({ block }) => createElement('div', null, block.title),
  },
  '@/components/school/SchoolResultBlock': {
    SchoolResultBlock: ({ block }) => createElement('div', null, block.title),
  },
  '@/components/tasks/TaskBlockRenderer': { TaskBlockRenderer: () => null },
});
const { expertDocument, expertWorkFromDto, expertTaskToCanonical } = load('@/lib/expert-adapter');
const { ExpertSolution } = load('@/components/expert/ExpertSolution');
const { SchoolResult } = load('@/components/school/SchoolResult');

function work() {
  const document = {
    schema_version: 'expert-review.v2',
    origin: 'structured_ai',
    phase: 'graded',
    solution_image_ids: [],
    rejection_reason: null,
    ocr: {
      answer: 'STANDALONE_ANSWER $\\cancel{\\pi}^{1}$',
      blocks: [{ id: 's1', title: 'Шаг', sources: [], content: { type: 'step', lines: ['x=1'] } }],
    },
    analysis: {
      block_reviews: [
        { block_id: 's1', status: 'correct', explanation: 'Верно', follows_from_block_ids: [] },
      ],
      findings: [],
      summary: null,
      checks: null,
      student_answer: null,
      strengths: [],
    },
    grading: { score: 2, criterion: 'Критерий', explanation: 'Верно' },
  };
  return {
    id: 'work',
    submissionId: 'submission',
    student: { id: 'student', firstName: 'Иван', lastName: 'Иванов', email: null, contact: null },
    taskNumber: 14,
    maxScore: 2,
    isDemo: true,
    status: 'draft',
    revision: 0,
    createdAt: '2026-10-25T12:00:00Z',
    updatedAt: '2026-10-25T12:00:00Z',
    task: {
      statement: 'Условие',
      content: null,
      referenceAnswer: 'PRIVATE_REFERENCE',
      referenceSolution: null,
    },
    images: [],
    aiResult: structuredClone(document),
    review: document,
    sentAt: null,
  };
}

test('standalone answer survives load, unrelated edit, save and reopen without an invented step or verdict', () => {
  const dto = work();
  const before = structuredClone(dto);
  const task = expertWorkFromDto(dto).tasks[0];
  assert.equal(task.recognizedAnswer, dto.review.ocr.answer);
  task.blocks[0].lines[0] = 'x=2';
  const saved = expertTaskToCanonical(task);
  assert.equal(saved.ocr.answer, dto.review.ocr.answer);
  assert.equal(saved.ocr.blocks.length, 1);
  assert.deepEqual(saved.analysis, dto.review.analysis);
  assert.equal(saved.analysis.student_answer, null);
  assert.equal(
    expertWorkFromDto({ ...dto, review: saved }).tasks[0].recognizedAnswer,
    dto.review.ocr.answer,
  );
  assert.deepEqual(dto, before);
});

test('null and absent answers preserve their wire shape for old documents', () => {
  for (const absent of [false, true]) {
    const dto = work();
    if (absent) delete dto.review.ocr.answer;
    else dto.review.ocr.answer = null;
    const task = expertWorkFromDto(dto).tasks[0];
    const saved = expertTaskToCanonical(task);
    assert.equal(Object.hasOwn(saved.ocr, 'answer'), !absent);
    assert.equal(task.recognizedAnswer, null);
  }
});

test('answer bounds count Unicode code points and malformed answers are rejected', () => {
  const dto = work();
  dto.review.ocr.answer = '𝑥'.repeat(16_000);
  assert.doesNotThrow(() => expertDocument(dto.review));
  for (const answer of [1, [], {}, '', ' ', 'x'.repeat(16_001), '𝑥'.repeat(16_001)]) {
    dto.review.ocr.answer = answer;
    assert.throws(() => expertDocument(dto.review));
  }
  dto.review.ocr.answer = 'x';
  dto.review.schema_version = 'expert-review.v1';
  assert.throws(() => expertDocument(dto.review));
});

test('both cabinets render standalone recognized answer read-only without reference-answer leakage', () => {
  const dto = work();
  const task = expertWorkFromDto(dto).tasks[0];
  const expert = renderToStaticMarkup(
    createElement(ExpertSolution, {
      task,
      selectedBlockId: null,
      onSelectBlock() {},
      onRevealBlock() {},
      onEditBlock() {},
    }),
  );
  const student = renderToStaticMarkup(
    createElement(SchoolResult, {
      submission: { status: 'returned', expertReview: { status: 'sent' }, result: dto.review },
      maxScore: 2,
    }),
  );
  for (const html of [expert, student]) {
    assert.match(html, /Ответ ученика/);
    assert.match(html, /STANDALONE_ANSWER/);
    assert.match(html, /katex/);
    assert.doesNotMatch(html, /PRIVATE_REFERENCE/);
    assert.doesNotMatch(html, /contenteditable|<textarea|<input/);
  }
});

test('structured and native figure limits count mathematical Unicode characters consistently', () => {
  const dto = work();
  const block = dto.review.ocr.blocks[0];
  block.title = '𝑥'.repeat(500);
  block.content.lines = ['𝑥'.repeat(16_000)];
  block.content.diagram = {
    type: 'number_line_v2',
    variable: '𝑥'.repeat(64),
    note: '𝑥'.repeat(2_000),
    points: [{ id: '𝑥'.repeat(128), value: '𝑥'.repeat(500), included: true, sign: null }],
    arcs: [],
  };
  const task = expertWorkFromDto(dto).tasks[0];
  assert.deepEqual(expertTaskToCanonical(task).ocr, dto.review.ocr);
  block.content.diagram.points[0].value += '𝑥';
  assert.throws(() => expertWorkFromDto(dto));
});
