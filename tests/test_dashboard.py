from fastapi.testclient import TestClient

from dashboard.app import create_app


def test_create_app_has_routes(tmp_path, permissive_safety):
    config_path = tmp_path / "settings.json"
    config_path.write_text('{"dataset_root": "F:/NPTEL_Contents"}', encoding="utf-8")
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    # page + health
    assert client.get('/').status_code == 200
    assert client.get('/api/health').status_code == 200
    # key API routes are reachable
    assert client.get('/api/status').status_code == 200
    assert client.get('/api/statistics').status_code == 200


def test_health_endpoint(tmp_path, permissive_safety):
    config_path = tmp_path / "settings.json"
    config_path.write_text('{}', encoding="utf-8")
    app = create_app(config_path=str(config_path))
    client = TestClient(app)
    r = client.get('/api/health')
    assert r.status_code == 200
    assert r.json()['ok'] is True
