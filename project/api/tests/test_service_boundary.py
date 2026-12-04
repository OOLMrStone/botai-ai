"""The AI HTTP service is independent of retired products and the test stand."""
import sys

from fastapi.testclient import TestClient
from pydantic import SecretStr

from api.application import create_app
from api.config import build_settings


def local_settings():
    settings = build_settings()
    settings.llm.provider = 'mock'
    settings.vision.provider = 'mock'
    settings.app.env = 'local'
    settings.internal_grading.enabled = False
    settings.internal_grading.token = SecretStr('boundary-test-token')
    settings.local_demo_ai.enabled = True
    settings.local_demo_ai.allow_live = False
    return settings


def test_retired_routes_are_absent_even_with_debug_environment(monkeypatch):
    monkeypatch.setenv('DEBUG_ENABLED', 'true')
    monkeypatch.setenv('DEBUG_TOKEN', 'unused-old-debug-token')
    with TestClient(create_app(local_settings())) as client:
        for path in ('/ui/', '/api/v1/tasks', '/api/v1/grade', '/api/v1/photo-check',
                     '/internal/v1/grading/capabilities', '/internal/v2/grading/capabilities',
                     '/debug/config'):
            assert client.get(path).status_code == 404, path
        assert client.get('/health').status_code == 200
        assert client.get('/internal/v3/grading/capabilities').status_code == 401


def test_readiness_is_configuration_only_without_constructing_provider(monkeypatch):
    def forbidden(*args, **kwargs):
        raise AssertionError('Readiness must not construct or call a model provider')
    monkeypatch.setattr('pipeline.common.helpers.system.provider.Provider', forbidden)
    with TestClient(create_app(local_settings())) as client:
        result = client.get('/health/ready')
        assert result.status_code == 200
        assert result.json()['status'] == 'ok'


def test_import_graph_does_not_load_archive_or_test_application():
    create_app(local_settings())
    assert not any(name == 'legacy' or name.startswith('legacy.') for name in sys.modules)
    assert not any(name == 'testing.app' or name.startswith('testing.app.') for name in sys.modules)
    assert not any(name == 'app' or name.startswith('app.') for name in sys.modules)
