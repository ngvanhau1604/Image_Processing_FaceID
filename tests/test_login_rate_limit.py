from fastapi.testclient import TestClient

from smartdoor.admin import LOGIN_FAILURE_LIMIT
from smartdoor.server import create_app
from smartdoor.setup import provision


def test_login_rate_limit_blocks_brute_force_but_not_other_user(tmp_path):
    app = create_app(tmp_path)
    with TestClient(app, base_url="https://testserver") as client:
        provision(app.state.store, "admin", "testing-only-pass")
        for _ in range(LOGIN_FAILURE_LIMIT):
            reply = client.post("/api/v1/login",
                                json={"username": "admin", "password": "wrong-password"})
            assert reply.status_code == 401
        blocked = client.post("/api/v1/login",
                              json={"username": "admin", "password": "testing-only-pass"})
        assert blocked.status_code == 429
        assert int(blocked.headers["Retry-After"]) > 0
        other = client.post("/api/v1/login",
                            json={"username": "other", "password": "wrong-password"})
        assert other.status_code == 401
