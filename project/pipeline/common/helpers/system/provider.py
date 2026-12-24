"""One bounded model call; provider transport never loads prompts or executes tools."""

import json
import re
import logging
import time
from urllib.parse import urlsplit

from openai import (AsyncOpenAI, APIError, APIConnectionError, APITimeoutError,
                    RateLimitError, DefaultAsyncHttpxClient)

from pipeline.common.helpers.system.errors import (LLMBadRequestError, LLMConfigError, LLMError,
                             LLMRateLimitError, LLMResponseFormatError, LLMTimeoutError)

log = logging.getLogger(__name__)
_MODEL_IDENTIFIER = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,127}')
_INTERRUPTED_FINISH_REASONS = frozenset({'aborted', 'insufficient_system_resource'})



def _finish_reason(completion):
    choices = getattr(completion, 'choices', None)
    if not isinstance(choices, (list, tuple)) or not choices:
        return None
    return getattr(choices[0], 'finish_reason', None)


def log_usage(kind, completion, started, *, output_limit=None):
    """Bounded completion metadata and usage; never include prompt or answer text."""
    usage = getattr(completion, 'usage', None)
    details = getattr(usage, 'completion_tokens_details', None)
    finish = _finish_reason(completion) or 'missing_choices'
    finish = finish if type(finish) is str and finish in {
        'stop', 'length', 'tool_calls', 'content_filter', 'function_call', 'missing_choices',
        *_INTERRUPTED_FINISH_REASONS} else 'other'

    def count(value):
        return value if type(value) is int and 0 <= value <= 100_000_000 else None

    identities = {
        'response_model': getattr(completion, 'model', None),
        'system_fingerprint': getattr(completion, 'system_fingerprint', None),
    }
    data = {
        'llm_kind': kind,
        **{key: value if type(value) is str and _MODEL_IDENTIFIER.fullmatch(value) else None
           for key, value in identities.items()},
        'finish_reason': finish,
        'prompt_tokens': count(getattr(usage, 'prompt_tokens', None)),
        'completion_tokens': count(getattr(usage, 'completion_tokens', None)),
        'reasoning_tokens': count(getattr(details, 'reasoning_tokens', None)),
        'output_limit': count(output_limit),
        'duration_ms': round((time.monotonic() - started) * 1000)}
    # ConsoleFormatter intentionally omits extras; keep essential bounded facts in both formats.
    log.info('llm call finish_reason=%s output_tokens=%s reasoning_tokens=%s output_limit=%s',
             finish, data['completion_tokens'], data['reasoning_tokens'], data['output_limit'], extra=data)


def require_complete(completion, output_limit, message):
    """Preserve the upstream completion cause without retaining its body or reasoning."""
    finish = _finish_reason(completion)
    if finish is None:
        cause = 'provider_empty_choices'
    elif finish == 'length':
        cause = 'provider_output_truncated'
    else:
        if type(finish) is str and finish in _INTERRUPTED_FINISH_REASONS:
            raise LLMError(message, retryable=True,
                           details={'provider_failure': 'provider_generation_interrupted'})
        return
    raise LLMResponseFormatError(message, details={'provider_failure': cause,
                                                  'output_limit': output_limit})


def provider_error(exc):
    """Classify upstream failures using SDK type/status only, never its private body."""
    status = getattr(exc, 'status_code', None)
    if isinstance(exc, APITimeoutError):
        return LLMTimeoutError('Модель не ответила вовремя. Повтори проверку', retryable=True,
                               details={'provider_failure': 'provider_timeout'})
    if isinstance(exc, APIConnectionError):
        return LLMError('Не удалось подключиться к модели. Повтори проверку', retryable=True,
                        details={'provider_failure': 'provider_connection_error'})
    if isinstance(exc, RateLimitError) or status == 429:
        return LLMRateLimitError('Модель временно перегружена. Повтори проверку', retryable=True,
                                 details={'provider_failure': 'provider_rate_limit'})
    if type(status) is int and 500 <= status <= 599:
        return LLMError('Сервис модели временно недоступен. Повтори проверку', retryable=True,
                        details={'provider_failure': 'provider_unavailable'})
    if status in (401, 403):
        return LLMConfigError('Сервис модели отклонил авторизацию сервера', retryable=False,
                              details={'provider_failure': 'provider_authentication'})
    if type(status) is int and 400 <= status <= 499:
        return LLMBadRequestError('Сервис модели отклонил запрос сервера',
                                  details={'provider_failure': 'provider_bad_request'})
    return LLMError('Модель не ответила. Попробуй проверить ещё раз', retryable=True,
                    details={'provider_failure': 'provider_error'})


class Provider:
    def __init__(self, settings, *, trust_env=True):
        if not settings.api_key:
            raise LLMConfigError('Не настроен ключ модели на сервере')
        if not settings.base_url:
            raise LLMConfigError('Укажи LLM_BASE_URL для выбранного подключения модели')
        self.settings = settings
        transport = ({'http_client': DefaultAsyncHttpxClient(trust_env=False, follow_redirects=False)}
                     if not trust_env else {})
        self.client = AsyncOpenAI(api_key=settings.api_key, base_url=settings.base_url,
                                  timeout=min(settings.timeout_s, 360), max_retries=0, **transport)

    async def _create_completion(self, **kwargs):
        return await self.client.chat.completions.create(**kwargs)

    async def close(self):
        await self.client.close()

    @property
    def _deepseek(self):
        return urlsplit(getattr(self.settings,'base_url','') or '').hostname=='api.deepseek.com'

    @property
    def supports_json_schema(self):
        return urlsplit(getattr(self.settings, 'base_url', '') or '').hostname == 'api.deepinfra.com'

    def _extra_body(self, *, think=True):
        body=dict(self.settings.extra_body or {})
        if self._deepseek or (self.supports_json_schema and self.settings.model.lower().startswith('deepseek-ai/')):
            body['thinking']={'type':'enabled' if think else 'disabled'}
        return body

    async def chat(self, messages, tools=None, plain=False, think=True, max_output_tokens=None, tool_choice=None, response_schema=None):
        """Use the requested reasoning mode on the native DeepSeek endpoint."""
        token_param = getattr(self.settings, 'token_param', 'auto')
        if token_param == 'auto':
            token_param = 'max_tokens'
        # DeepSeek tool turns require reasoning on every previous assistant turn.
        # Keep it transient and local to this stage; never mutate caller history.
        if not think:
            messages=[{k:v for k,v in message.items() if k!='reasoning_content'} for message in messages]
        elif tools and self._deepseek:
            messages=[dict(message,reasoning_content=message.get('reasoning_content',''))
                      if message.get('role')=='assistant' else message for message in messages]
        kwargs = dict(model=self.settings.model, messages=messages)
        kwargs[token_param] = (max(self.settings.max_output_tokens, 8000)
                               if max_output_tokens is None else max_output_tokens)
        if tools:
            kwargs.update(tools=tools, parallel_tool_calls=False)
            if tool_choice is not None:kwargs['tool_choice']=tool_choice
        elif response_schema is not None:
            kwargs['response_format'] = dict(type='json_schema', json_schema=dict(
                name='regions', strict=True, schema=response_schema))
        elif not plain:
            kwargs['response_format'] = {'type': 'json_object'}
        extra_body=self._extra_body(think=think)
        if extra_body:kwargs['extra_body']=extra_body
        try:
            started = time.monotonic()
            completion = await self._create_completion(**kwargs)
        except APIError as exc:
            raise provider_error(exc) from None
        log_usage('tools' if tools else ('plain' if plain else 'prepare'), completion, started,
                  output_limit=kwargs.get(token_param))
        require_complete(completion, kwargs.get(token_param), 'Модель не завершила ответ. Повтори проверку')
        message = getattr(completion.choices[0], 'message', None)
        if not callable(getattr(message, 'model_dump', None)):
            raise LLMResponseFormatError('Missing provider message')
        return message.model_dump(exclude_none=True)

    async def transcribe(self, prompt, *image_parts):
        """One literal reading of image strips or photos, with reasoning enabled."""
        token_param = getattr(self.settings, 'token_param', 'auto')
        if token_param == 'auto':
            token_param = 'max_tokens'
        kwargs = dict(model=self.settings.model,
                      messages=[{'role': 'user', 'content': [{'type': 'text', 'text': prompt}, *image_parts]}])
        kwargs[token_param] = 8000
        extra_body=self._extra_body()
        if extra_body:kwargs['extra_body']=extra_body
        try:
            started = time.monotonic()
            completion = await self._create_completion(**kwargs)
        except APIError as exc:
            raise provider_error(exc) from None
        log_usage('reader', completion, started, output_limit=kwargs[token_param])
        require_complete(completion, kwargs[token_param], 'Модель не завершила расшифровку')
        return completion.choices[0].message.content or ''

