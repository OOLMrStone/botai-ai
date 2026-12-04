"""Offline test defaults; never inherit a developer's live provider configuration."""
import os

os.environ.update({
    'APP_ENV': 'local', 'APP_LOG_LEVEL': 'WARNING', 'APP_LOG_FORMAT': 'console',
    'LLM_PROVIDER': 'mock', 'LLM_VISION_PROVIDER': 'mock', 'LLM_MODEL': 'mock-model',
    'LLM_API_KEY': '', 'LLM_VISION_API_KEY': '', 'LLM_MAX_RETRIES': '2',
    'INTERNAL_GRADING_ENABLED': 'false', 'INTERNAL_GRADING_TOKEN': 'offline-test-token',
    'LOCAL_DEMO_AI_ENABLED': 'false', 'LOCAL_DEMO_AI_ALLOW_LIVE': 'false',
    'LOCAL_DEMO_AI_FIGURES_ENABLED': 'false',
})

import pytest


@pytest.fixture
def settings():
    from api.config import build_settings
    return build_settings()
