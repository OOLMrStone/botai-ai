"""Record bounded transport events without prompt or response bodies."""
import time
from uuid import uuid4
from pipeline.common.helpers.system.errors import ServiceError
from pipeline.common.helpers.validation.diagnostics import classify

class ObservedProvider:
    def __init__(self, provider, trace, phase, counters=None):
        self.provider, self.trace, self.phase = provider, trace, phase
        self.counters = {} if counters is None else counters

    @property
    def supports_json_schema(self):
        return getattr(self.provider, 'supports_json_schema', False)

    def for_phase(self, phase):
        return ObservedProvider(self.provider, self.trace, phase, self.counters)

    async def _call(self, operation, *args, **kwargs):
        attempt = self.counters.get(self.phase, 0) + 1
        self.counters[self.phase] = attempt
        call_id, started = str(uuid4()), time.monotonic()
        data = {'call_id': call_id, 'operation': operation, **self.trace.step_context}
        self.trace.emit('model_started', self.phase, data)
        try:
            result = await getattr(self.provider, operation)(*args, **kwargs)
        except BaseException as exc:
            reason = exc.details.get('provider_failure') if isinstance(exc, ServiceError) else None
            cause = {'error_code': reason} if type(reason) is str and reason in {
                'provider_empty_choices', 'provider_output_truncated'} else {}
            try:
                self.trace.emit('model_failed', self.phase, {**(classify(exc, self.phase) if isinstance(exc, ServiceError) else {}), **data,
                                'duration_ms': int((time.monotonic() - started) * 1000),
                                'code': exc.code if isinstance(exc, ServiceError) else 'cancelled_or_internal_error',
                                **cause})
            except ServiceError:
                # Preserve the provider failure; run_step must not dispatch again without evidence.
                if isinstance(exc, ServiceError):
                    exc._trace_unavailable = True
            raise
        self.trace.emit('model_completed', self.phase,
                        {**data, 'duration_ms': int((time.monotonic() - started) * 1000)})
        return result

    async def chat(self, messages, tools=None, **kwargs):
        return await self._call('chat', messages, tools, **kwargs)

    async def transcribe(self, prompt, *images):
        return await self._call('transcribe', prompt, *images)

