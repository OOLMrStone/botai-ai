"""Health endpoints inspect current settings without model or archive access."""
from fastapi import APIRouter, Request
from api import __version__

router = APIRouter(tags=['health'])


@router.get('/health')
async def health(request: Request):
    settings = request.app.state.settings
    return {'status': 'ok', 'version': __version__, 'env': settings.app.env,
            'llm_provider': settings.llm.provider, 'debug_tools': False}


@router.get('/health/ready')
async def ready(request: Request):
    settings = request.app.state.settings
    def describe(provider):
        return {'provider': provider.provider, 'model': provider.model,
                'configured': provider.provider == 'mock' or bool(provider.api_key and provider.base_url)}
    llm, vision = describe(settings.llm), describe(settings.vision_llm)
    return {'status': 'ok' if llm['configured'] and vision['configured'] else 'degraded',
            'llm': llm, 'vision': vision}
