"""HTTP boundary for the independent task-checking microservice."""
import asyncio
from contextlib import asynccontextmanager
import logging
import time

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from api import __version__, routes, health
from api.config import Settings, get_settings
from api.middleware import GradingMiddleware
from pipeline.common.helpers.system.context import get_request_id, new_id, set_request_id
from pipeline.common.helpers.system.errors import ServiceError
from pipeline.common.helpers.system.logging import configure_logging
from pipeline.common.helpers.system.observability import RunStore

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app):
    async def cleanup_records():
        while True:
            app.state.grading_v3_store.cleanup()
            await asyncio.sleep(30)

    cleanup = asyncio.create_task(cleanup_records()) if hasattr(app.state, 'grading_v3_store') else None
    logger.info('AI checking service started')
    try:
        yield
    finally:
        if cleanup is not None:
            cleanup.cancel()
            await asyncio.gather(cleanup, return_exceptions=True)
        logger.info('AI checking service stopped')


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    settings.internal_grading.check_enabled()
    configure_logging(settings.app.log_level, settings.app.log_format)
    app = FastAPI(
        title='BotAI task checking service',
        description='Проверка сфотографированных решений заданий 14–20.',
        version=__version__, lifespan=lifespan,
        docs_url=None if settings.app.is_prod else '/docs', redoc_url=None,
        openapi_url=None if settings.app.is_prod else '/openapi.json',
    )
    app.state.settings = settings
    app.state.photo_active = 0
    app.add_middleware(CORSMiddleware, allow_origins=settings.app.cors_origin_list,
                       allow_credentials=False, allow_methods=['*'], allow_headers=['*'])

    @app.middleware('http')
    async def request_context(request: Request, call_next):
        request_id = request.headers.get('X-Request-ID') or new_id()
        set_request_id(request_id)
        started = time.perf_counter()
        response = await call_next(request)
        # Grading middleware owns the validated UUID and has already stamped it.
        response.headers.setdefault('X-Request-ID', request_id)
        logger.info('%s %s -> %s', request.method, request.url.path, response.status_code,
                    extra={'duration_ms': int((time.perf_counter() - started) * 1000)})
        return response

    @app.exception_handler(ServiceError)
    async def service_error_handler(request: Request, exc: ServiceError):
        payload = exc.to_payload()
        payload['request_id'] = get_request_id()
        logger.log(logging.ERROR if exc.status_code >= 500 else logging.INFO,
                   'service error: %s', exc.code)
        return JSONResponse(status_code=exc.status_code, content=payload)

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        # Return schema facts only, without input values supplied by the caller.
        issues = [{'loc': list(item['loc']), 'type': item['type']} for item in exc.errors()]
        return JSONResponse(status_code=422, content={
            'error': {'code': 'request_validation_error', 'message': 'Тело запроса не прошло валидацию',
                      'details': {'errors': issues}}, 'request_id': get_request_id()})

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        logger.error('Unhandled service exception: %s', type(exc).__name__)
        return JSONResponse(status_code=500, content={
            'error': {'code': 'internal_error', 'message': 'Не удалось завершить проверку', 'details': {}},
            'request_id': get_request_id()})

    enabled = settings.internal_grading.enabled or (settings.local_demo_ai.enabled and not settings.app.is_prod)
    if enabled:
        token = settings.internal_grading.token
        if token is None or not token.get_secret_value().strip():
            raise ValueError('INTERNAL_GRADING_TOKEN is required when the checking API is enabled')
        app.state.grading_v3_store = RunStore()
        app.add_middleware(GradingMiddleware, settings=settings, store=app.state.grading_v3_store)
        app.include_router(routes.router)
    app.include_router(health.router)
    return app
