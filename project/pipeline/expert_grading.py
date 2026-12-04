"""Grade an expert's completed analysis without running OCR or analysis again."""
import json
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from pipeline.common.helpers.system.errors import LLMResponseFormatError, ServiceError
from pipeline.common.helpers.system.errors import InternalGradingError, canonical_uuid
from pipeline.common.helpers.system.provider import Provider
from pipeline.common.helpers.validation.json import parse_response

CONTRACT_VERSION = 'expert-grading.v1'
MAX_BODY_BYTES = 1024 * 1024
Text = Annotated[str, Field(max_length=200_000)]
Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Identifiers = Annotated[list[Identifier], Field(max_length=200)]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)


class Task(StrictModel):
    id: str
    task_number: int
    max_score: int
    statement: Annotated[str, Field(min_length=1, max_length=16_000)]
    reference_answer: Annotated[str, Field(min_length=1, max_length=16_000)]
    reference_solution: Annotated[str, Field(min_length=1, max_length=32_000)] | None

    @model_validator(mode='after')
    def valid_snapshot(self):
        if not canonical_uuid(self.id) or not self.statement.strip() or not self.reference_answer.strip():
            raise ValueError('Invalid task snapshot')
        if self.reference_solution is not None and not self.reference_solution.strip():
            raise ValueError('Invalid reference solution')
        return self


class BlockReview(StrictModel):
    block_id: Identifier
    status: Literal['correct', 'error', 'warning', 'follow_through'] | None
    explanation: Text | None
    follows_from_block_ids: Identifiers


class Finding(StrictModel):
    id: Identifier
    block_ids: Identifiers
    kind: Literal['error', 'warning']
    code: Identifier | None
    description: Text
    where: Text | None
    correct_version: Text | None
    advice: Text | None


class Check(StrictModel):
    is_correct: bool
    reason: Text


class Completeness(StrictModel):
    is_complete: bool
    reason: Text


class Checks(StrictModel):
    domain: Check | None
    transformations: Check | None
    completeness: Completeness


class StudentAnswer(StrictModel):
    text: Text
    is_correct: bool


class Analysis(StrictModel):
    block_reviews: Annotated[list[BlockReview], Field(max_length=200)]
    summary: Text | None
    checks: Checks | None
    student_answer: StudentAnswer | None
    strengths: Annotated[list[Text], Field(max_length=200)]
    findings: Annotated[list[Finding], Field(max_length=200)]


class GradingRequest(StrictModel):
    contract_version: Literal['expert-grading.v1']
    task: Task
    ocr_block_ids: Annotated[list[Identifier], Field(min_length=1, max_length=200)]
    analysis: Analysis

    @model_validator(mode='after')
    def valid_references(self):
        if not (self.analysis.summary and self.analysis.summary.strip()) and not (
                self.analysis.block_reviews and all(item.status is not None for item in self.analysis.block_reviews)):
            raise ValueError('Expert analysis is not completed')
        ids = self.ocr_block_ids
        reviews = {item.block_id: item for item in self.analysis.block_reviews}
        if len(set(ids)) != len(ids) or len(reviews) != len(self.analysis.block_reviews) or set(reviews) != set(ids):
            raise ValueError('Reviews must match OCR IDs exactly')
        order = {item: index for index, item in enumerate(ids)}
        for item in reviews.values():
            refs = item.follows_from_block_ids
            if len(refs) != len(set(refs)):
                raise ValueError('Duplicate dependency')
            if item.status == 'follow_through':
                if not refs or any(ref not in reviews or reviews[ref].status != 'error'
                                   or order[ref] >= order[item.block_id] for ref in refs):
                    raise ValueError('Follow-through requires an earlier error')
            elif refs:
                raise ValueError('Only follow-through has dependencies')
        findings = self.analysis.findings
        if len({item.id for item in findings}) != len(findings):
            raise ValueError('Duplicate finding')
        for item in findings:
            if len(set(item.block_ids)) != len(item.block_ids) or not set(item.block_ids) <= set(ids):
                raise ValueError('Invalid finding references')
        return self


class LocalFinding(Finding):
    """Canonical v2 preserves an explicitly supplied deduction, including zero."""
    penalty: Annotated[int, Field(ge=0)] | None = None

    @model_validator(mode='after')
    def supplied_penalty_is_not_null(self):
        if 'penalty' in self.model_fields_set and self.penalty is None:
            raise ValueError('Penalty must be an integer when present')
        return self


class LocalAnalysis(Analysis):
    findings: Annotated[list[LocalFinding], Field(max_length=200)]


class LocalGradingRequest(GradingRequest):
    analysis: LocalAnalysis

    @model_validator(mode='after')
    def penalty_bounds(self):
        if any(item.penalty is not None and item.penalty > self.task.max_score
               for item in self.analysis.findings):
            raise ValueError('Penalty exceeds the task maximum')
        return self


class V3BlockReview(BlockReview):
    status: Literal['correct','error','warning','follow_through','uncertain'] | None


class V3Analysis(LocalAnalysis):
    block_reviews: Annotated[list[V3BlockReview], Field(max_length=200)]


class V3GradingRequest(LocalGradingRequest):
    analysis: V3Analysis


class Grade(StrictModel):
    score: int
    criterion: Annotated[str, Field(min_length=1, max_length=16_000)]
    explanation: Annotated[str, Field(min_length=1, max_length=16_000)]


class GradingResponse(StrictModel):
    grading: Grade


def validate_grade(raw: str, max_score: int) -> GradingResponse:
    """Check the complete wire response without changing any returned bytes."""
    try:
        if type(raw) is not str or len(raw) > 128_000 or len(raw.encode('utf-8')) > 128_000:
            raise ValueError('Response too large or not text')
        decoded = parse_response(raw)
        json.dumps(decoded, ensure_ascii=False).encode('utf-8')
        value = GradingResponse.model_validate(decoded)
        grade = value.grading
        if not 0 <= grade.score <= max_score or not grade.criterion.strip() or not grade.explanation.strip():
            raise ValueError('Invalid grade')
    except (ValueError, RecursionError):
        raise LLMResponseFormatError('Стадия оценки вернула недопустимый ответ', retryable=False) from None
    return value


def parse_request(raw: bytes, *, local_v2: bool = False, local_v3: bool = False) -> GradingRequest:
    if len(raw) > MAX_BODY_BYTES:
        raise InternalGradingError('upload_too_large', 'Данные анализа слишком большие', 413)
    try:
        value = parse_response(raw.decode('utf-8').strip())
        if isinstance(value, dict) and value.get('contract_version') != CONTRACT_VERSION:
            raise InternalGradingError('unsupported_contract', 'Версия контракта проверки не поддерживается')
        json.dumps(value, ensure_ascii=False).encode('utf-8')
        request_type = V3GradingRequest if local_v3 else LocalGradingRequest if local_v2 else GradingRequest
        return request_type.model_validate(value)
    except (ValueError, RecursionError):
        raise InternalGradingError('invalid_expert_analysis', 'Некорректные данные экспертного анализа') from None


async def grade_analysis(request: GradingRequest, settings, package, *, provider=None, trace=None) -> str:
    """Grade accepted expert analysis; bounded retries never restart OCR or analysis."""
    from pipeline.files import instruction
    from pipeline.retries import invalid_response, run_step
    from pipeline.common.helpers.system.observed_provider import ObservedProvider
    from pipeline.common.helpers.validation.tex_validation import tex_errors

    if settings.llm.provider == 'mock' and provider is None:
        count = sum(item.status == 'error' for item in request.analysis.block_reviews)
        raw = json.dumps({'grading': {
            'score': max(0, request.task.max_score - count),
            'criterion': 'Демонстрационная оценка mock',
            'explanation': 'Тест интерфейса: максимум минус число error-блоков. Это не математическая оценка.',
        }}, ensure_ascii=False)
        validate_grade(raw, request.task.max_score)
        return raw
    # Instructions are read before provider construction: missing files cannot dispatch a call.
    system = (instruction('expert_grading.md') + '\n\ncriteria.md\n'
              + package['criteria.md'] + '\n\nanalysis_specialties.md\n' + package['analysis_specialties.md'])
    repair = instruction('expert_tex_repair.md')
    messages = [
        {'role': 'system', 'content': system},
        {'role': 'user', 'content': json.dumps({
            'task': request.task.model_dump(),
            'analysis': request.analysis.model_dump(exclude_unset=True)}, ensure_ascii=False)},
    ]
    provider = provider or Provider(settings.llm)
    observed = ObservedProvider(provider, trace, 'grading') if trace is not None else provider
    try:
        async def operation(attempt):
            message = await observed.chat(messages)
            if type(message) is not dict or message.get('tool_calls'):
                raise invalid_response('Стадия оценки вернула недопустимый ответ',
                                       ['$.grading: invalid_stage_response'])
            raw = message.get('content')
            try:
                validate_grade(raw, request.task.max_score)
            except LLMResponseFormatError:
                raise invalid_response('Стадия оценки вернула недопустимый ответ',
                                       ['$.grading: invalid_stage_response']) from None
            errors = await tex_errors(parse_response(raw))
            if errors:
                messages.extend([{'role': 'assistant', 'content': raw},
                                 {'role': 'user', 'content': repair + '\n'.join(errors)}])
                raise invalid_response('Некорректная формула в оценке', errors)
            return raw

        return await run_step(trace, 'grading', 'grading.expert', operation)
    finally:
        await provider.close()
