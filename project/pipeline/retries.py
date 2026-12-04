"""Pipeline diagnostics around the task-independent retry executor."""
from collections import Counter

from pipeline.common.helpers.system.errors import LLMError, LLMResponseFormatError, ServiceError
from pipeline.common.helpers.system.retry import MAX_ATTEMPTS, backoff, retry
from pipeline.common.helpers.validation.diagnostics import classify, invalid_response


def retryable(error):
    return (isinstance(error, LLMError) and not getattr(error, '_trace_unavailable', False)
            and (isinstance(error, LLMResponseFormatError) or error.retryable))


async def run_step(trace, phase, step, operation):
    counts = Counter()

    async def invoke(attempt):
        if trace is not None:
            trace.step_context = {'phase': phase, 'step': step, 'attempt': attempt,
                                  'max_attempts': MAX_ATTEMPTS, 'failure_counts': dict(counts)}
        return await operation(attempt)

    def failed(exc, attempt, exhausted, may_retry):
        if not isinstance(exc, LLMError):
            return False
        facts = classify(exc, phase)
        counts[facts['failure_category']] += 1
        facts.update(phase=phase, step=step, attempt=attempt, max_attempts=MAX_ATTEMPTS,
                     failure_counts=dict(counts), exhausted=exhausted, retryable=may_retry)
        exc.details.update(facts)
        if trace is not None and not getattr(exc, '_trace_unavailable', False):
            trace.step_context = facts
            try:
                if isinstance(exc, LLMResponseFormatError):
                    trace.emit('validation_failed', phase, {**facts, 'valid': False, 'code': exc.code})
                if may_retry and not exhausted:
                    trace.emit('retry', phase, {**facts, 'attempt': attempt + 1,
                                               'code': facts['reason_code']})
            except ServiceError:
                raise exc from None
        return facts['failure_category'] != 'model_response'

    result = await retry(invoke, is_retryable=retryable, on_failure=failed)
    if trace is not None:
        trace.step_context = {}
    return result
