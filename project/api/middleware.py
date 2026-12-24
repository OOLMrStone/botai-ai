"""Authentication, bounded uploads and request lifetime for the AI service."""
import asyncio
from dataclasses import dataclass
import hmac
import re
from uuid import uuid4

from starlette.datastructures import Headers
from starlette.requests import ClientDisconnect
from starlette.responses import JSONResponse

from pipeline import expert_grading
from pipeline.common.helpers.system.errors import ServiceError, InternalGradingError, canonical_uuid
from pipeline.common.helpers.validation.diagnostics import classify, safe_diagnostics
from api.contracts import INTERNAL_PATH, CONTRACT_VERSION

PREPARED_BODY_BYTES = 33 * 1024 * 1024
MANUAL_BODY_BYTES = 41 * 1024 * 1024
RUN_PATH = re.compile(re.escape(INTERNAL_PATH) + r'/runs/([^/]+)/(events|artifacts)(?:/([^/]+))?$')
ACK_PATH = re.compile(re.escape(INTERNAL_PATH) + r'/runs/([^/]+)$')


def live_calls_allowed(settings):
    return settings.internal_grading.enabled or settings.local_demo_ai.allow_live


@dataclass
class RunContext:
    run_id: str
    settings: object
    provider_mode: str
    package_id: str = 'none'
    trace: object = None
    body_error: object = None
    contract_version: str = CONTRACT_VERSION

    def headers(self):
        return {'X-Request-ID': self.run_id, 'Cache-Control': 'no-store',
                'X-Grading-Contract-Version': self.contract_version,
                'X-Grading-Provider-Mode': self.provider_mode, 'X-Grading-Package-Id': self.package_id}


def failure_details(run, error):
    phase = run.trace.active_phase if run.trace is not None else 'input'
    context = run.trace.step_context if run.trace is not None else {}
    return safe_diagnostics({**context, **classify(error, phase)})


def error_response(run, code, message, status, *, error=None):
    error = error or InternalGradingError(code, message, status)
    return JSONResponse({'error': {'code': code, 'message': message, 'details': failure_details(run, error)},
                         'request_id': run.run_id}, status_code=status, headers=run.headers())


def finish_failure(run, error, *, cancelled=False):
    if run.trace is not None:
        if isinstance(error, str):
            error = InternalGradingError(error, '', 500)
        try:
            run.trace.emit('cancelled' if cancelled else 'failed', run.trace.active_phase,
                           {'code': error.code, **({} if cancelled else failure_details(run, error))})
        except (ServiceError, ValueError):
            pass  # A full/expired evidence store must not replace the original failure.


class GradingMiddleware:
    """No body is read until service authentication and bounded-dispatch checks pass."""
    internal_path = INTERNAL_PATH
    contract_version = CONTRACT_VERSION
    state_key = 'grading_v3_run'
    run_pattern = RUN_PATH
    ack_pattern = ACK_PATH
    extra_post_paths = ('/from-images', '/grade-analysis')

    def __init__(self, app, settings, store):
        self.app, self.settings, self.store = app, settings, store

    async def __call__(self, scope, receive, send):
        path = scope.get('path', '')
        if scope['type'] != 'http' or not (path == self.internal_path or path.startswith(self.internal_path + '/')):
            return await self.app(scope, receive, send)
        settings = self.settings.model_copy(deep=True)
        headers = Headers(scope=scope)
        ids = headers.getlist('x-request-id')
        valid_id = len(ids) == 1 and canonical_uuid(ids[0])
        run = RunContext(ids[0] if valid_id else str(uuid4()), settings,
                         'mock' if settings.llm.provider == 'mock' else 'live')
        run.contract_version = self.contract_version
        is_expert = path == self.internal_path + '/grade-analysis'
        if is_expert:
            run.contract_version = expert_grading.CONTRACT_VERSION
        authorization = headers.getlist('authorization')
        secret = settings.internal_grading.token.get_secret_value()
        if len(authorization) != 1 or not hmac.compare_digest(authorization[0].encode(), ('Bearer ' + secret).encode()):
            response = error_response(run, 'service_unauthorized', 'Нет доступа к сервису проверки', 401)
            response.headers['WWW-Authenticate'] = 'Bearer'
            return await response(scope, receive, send)
        match = self.run_pattern.fullmatch(path)
        ack = self.ack_pattern.fullmatch(path)
        if path in (self.internal_path, *(self.internal_path + suffix for suffix in self.extra_post_paths)):
            method = 'POST'
        elif path == self.internal_path + '/capabilities':
            method = 'GET'
        elif ack and canonical_uuid(ack[1]):
            method = 'DELETE'
            run.run_id = ack[1]
        elif match and canonical_uuid(match[1]) and (match[3] is None or canonical_uuid(match[3])):
            method = 'GET'
            run.run_id = match[1]
            try:
                run.provider_mode, run.package_id = self.store.provenance(run.run_id)
            except ServiceError as exc:
                return await error_response(run, exc.code, exc.message, exc.status_code)(scope, receive, send)
        else:
            return await error_response(run, 'not_found', 'Маршрут не найден', 404)(scope, receive, send)
        if scope['method'] != method:
            return await error_response(run, 'method_not_allowed', 'Метод не поддерживается', 405)(scope, receive, send)
        if method == 'POST' and not valid_id:
            return await error_response(run, 'invalid_request_id', 'Нужен UUID запуска проверки', 422)(scope, receive, send)
        if method == 'POST' and run.provider_mode == 'live' and not live_calls_allowed(settings):
            return await error_response(run, 'live_provider_disabled', 'Реальные вызовы модели выключены', 503)(scope, receive, send)
        limit = MANUAL_BODY_BYTES if path.endswith('/from-images') else PREPARED_BODY_BYTES
        if is_expert:
            limit = expert_grading.MAX_BODY_BYTES
        lengths = headers.getlist('content-length')
        if method == 'POST' and lengths:
            if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
                return await error_response(run, 'invalid_multipart', 'Некорректный размер запроса', 422)(scope, receive, send)
            if len(lengths[0]) > 12 or int(lengths[0]) > limit:
                return await error_response(run, 'upload_too_large', 'Общий размер фотографий слишком большой', 413)(scope, receive, send)
        if method == 'POST':
            if scope['app'].state.photo_active >= settings.photo.concurrency:
                return await error_response(run, 'grading_busy', 'Сервис занят. Попробуй позже', 429)(scope, receive, send)
            try:
                run.trace = self.store.start(run.run_id, provider_mode=run.provider_mode)
            except ServiceError as exc:
                return await error_response(run, exc.code, exc.message, exc.status_code)(scope, receive, send)
        scope.setdefault('state', {})[self.state_key] = run
        scope['headers'] = [(key, value) for key, value in scope['headers'] if key.lower() != b'x-request-id']
        scope['headers'].append((b'x-request-id', run.run_id.encode('ascii')))
        received, started, body_error = 0, False, None

        async def bounded_receive():
            nonlocal received, body_error
            message = await receive()
            if message['type'] == 'http.disconnect':
                body_error = InternalGradingError('upload_disconnected', 'Загрузка фотографий прервана', 400)
                run.body_error = body_error
                return message
            received += len(message.get('body', b''))
            if received > limit:
                body_error = InternalGradingError('upload_too_large', 'Общий размер фотографий слишком большой', 413)
                run.body_error = body_error
                raise body_error
            return message

        async def stamped_send(message):
            nonlocal started
            if message['type'] == 'http.response.start':
                started = True
                extra = {key.lower().encode(): value.encode() for key, value in run.headers().items()}
                message = {**message, 'headers': [(key, value) for key, value in message.get('headers', [])
                                                   if key.lower() not in extra] + list(extra.items())}
            await send(message)

        try:
            async with asyncio.timeout(min(settings.photo.deadline_seconds, 360)) as timeout:
                if method == 'POST':
                    run.trace.deadline = timeout.when()
                await self.app(scope, bounded_receive, stamped_send)
        except BaseException as exc:
            if started:
                raise
            if isinstance(exc, asyncio.CancelledError):
                finish_failure(run, 'cancelled', cancelled=True)
                raise
            if body_error is not None:
                error = body_error
            elif isinstance(exc, TimeoutError):
                error = InternalGradingError('llm_timeout', 'Проверка не завершилась за отведённое время', 504)
            elif isinstance(exc, ClientDisconnect):
                error = InternalGradingError('upload_disconnected', 'Загрузка фотографий прервана', 400)
            elif isinstance(exc, ServiceError):
                error = exc
            elif isinstance(exc, Exception):
                error = InternalGradingError('internal_error', 'Не удалось завершить проверку', 500)
            else:
                raise
            finish_failure(run, error)
            await error_response(run, error.code, error.message, error.status_code, error=error)(scope, receive, send)


