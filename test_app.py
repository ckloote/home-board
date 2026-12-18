import hashlib
import importlib
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

TOKENS = {"muse": "muse-token", "sleeper": "sleeper-token"}


@pytest.fixture()
def clients(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text(
        "boards: [kitchen, desk]\n"
        "writers:\n"
        f"  muse: {{token_sha256: {hashlib.sha256(b'muse-token').hexdigest()}, boards: [kitchen, desk]}}\n"
        f"  sleeper: {{token_sha256: {hashlib.sha256(b'sleeper-token').hexdigest()}, boards: [desk]}}\n"
    )
    monkeypatch.setenv("BOARD_CONFIG", str(cfg))
    monkeypatch.setenv("BOARD_DATA", str(tmp_path / "data"))
    import app
    importlib.reload(app)
    return app, TestClient(app.api_app), TestClient(app.display_app)


def auth(w):
    return {"Authorization": f"Bearer {TOKENS[w]}"}


def test_requires_token(clients):
    _, api, _ = clients
    assert api.get("/api/boards").status_code == 401
    assert api.get("/api/boards", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_board_scope(clients):
    _, api, _ = clients
    r = api.put("/api/boards/kitchen/cards/x", headers=auth("sleeper"), json={"title": "hi"})
    assert r.status_code == 403
    assert api.get("/api/boards/garage", headers=auth("muse")).status_code == 404


def test_write_read_display(clients):
    _, api, disp = clients
    r = api.put("/api/boards/desk/cards/lineup", headers=auth("sleeper"),
                json={"title": "Lineup", "items": ["A", "B"], "priority": 1})
    assert r.status_code == 200
    data = disp.get("/b/desk/data.json").json()
    assert [c["id"] for c in data["cards"]] == ["sleeper.lineup"]
    assert data["cards"][0]["source"] == "sleeper"
    assert disp.get("/b/desk").status_code == 200
    assert disp.get("/b/nope/data.json").status_code == 404


def test_ownership(clients):
    _, api, _ = clients
    api.put("/api/boards/desk/cards/lineup", headers=auth("sleeper"), json={"title": "Lineup"})
    # Muse can read it, but its delete of the same id targets its own namespace
    cards = api.get("/api/boards/desk", headers=auth("muse")).json()["cards"]
    assert len(cards) == 1
    assert api.delete("/api/boards/desk/cards/lineup", headers=auth("muse")).status_code == 404
    api.put("/api/boards/desk/cards/lineup", headers=auth("muse"), json={"title": "Muse"})
    cards = api.get("/api/boards/desk", headers=auth("muse")).json()["cards"]
    assert sorted(c["id"] for c in cards) == ["muse.lineup", "sleeper.lineup"]
    assert api.delete("/api/boards/desk/cards", headers=auth("muse")).json()["removed"] == 1


def test_expiry(clients):
    app, api, disp = clients
    api.put("/api/boards/kitchen/cards/soon", headers=auth("muse"),
            json={"title": "soon", "ttl_minutes": 5})
    real_now = app._now
    app._now = lambda: real_now() + timedelta(minutes=10)
    try:
        assert disp.get("/b/kitchen/data.json").json()["cards"] == []
    finally:
        app._now = real_now


def test_validation_and_limits(clients):
    app, api, _ = clients
    assert api.put("/api/boards/kitchen/cards/Bad!Id", headers=auth("muse"),
                   json={"title": "x"}).status_code == 422
    assert api.put("/api/boards/kitchen/cards/x", headers=auth("muse"),
                   json={"title": "x" * 81}).status_code == 422
    assert api.put("/api/boards/kitchen/cards/x", headers=auth("muse"),
                   json={"title": "x", "items": ["y" * 121]}).status_code == 422
    for i in range(app.MAX_CARDS_PER_WRITER):
        assert api.put(f"/api/boards/kitchen/cards/c{i}", headers=auth("muse"),
                       json={"title": "x"}).status_code == 200
    assert api.put("/api/boards/kitchen/cards/one-more", headers=auth("muse"),
                   json={"title": "x"}).status_code == 409
    # updating an existing card still works at the limit
    assert api.put("/api/boards/kitchen/cards/c0", headers=auth("muse"),
                   json={"title": "y"}).status_code == 200


def test_rate_limit(clients):
    app, api, _ = clients
    codes = [api.put("/api/boards/desk/cards/r", headers=auth("muse"), json={"title": "x"}).status_code
             for _ in range(app.WRITES_PER_MINUTE + 1)]
    assert codes[-1] == 429 and set(codes[:-1]) == {200}


def test_muse_only_listener_refuses_other_tokens(clients, monkeypatch):
    app, api, _ = clients
    monkeypatch.setenv("BOARD_API_WRITERS", "muse")
    assert api.get("/api/boards", headers=auth("muse")).status_code == 200
    r = api.put("/api/boards/desk/cards/x", headers=auth("sleeper"), json={"title": "x"})
    assert r.status_code == 403
    assert api.get("/api/boards", headers={"Authorization": "Bearer nope"}).status_code == 401


def _config_error(tmp_path, monkeypatch, hash_value, writers_env=None):
    import app
    cfg = tmp_path / "bad.yaml"
    cfg.write_text(f'boards: [kitchen]\nwriters:\n  muse: {{token_sha256: "{hash_value}", boards: [kitchen]}}\n')
    if writers_env:
        monkeypatch.setenv("BOARD_API_WRITERS", writers_env)
    with pytest.raises(ValueError) as exc:
        app.load_config(cfg)
    return str(exc.value)


def test_config_errors_say_what_is_wrong(tmp_path, monkeypatch):
    good = hashlib.sha256(b"t").hexdigest()
    assert "stdin marker" in _config_error(tmp_path, monkeypatch, good + "  -")
    assert "64 hex characters" in _config_error(tmp_path, monkeypatch, "replace-with-64-hex-chars")
    assert "64 hex characters" in _config_error(tmp_path, monkeypatch, "z" * 64)
    assert "not in the config" in _config_error(tmp_path, monkeypatch, good, writers_env="sleeper")


def test_bad_config_stops_startup(tmp_path, monkeypatch):
    cfg = tmp_path / "config.yaml"
    cfg.write_text("boards: [kitchen]\nwriters:\n  muse: {token_sha256: placeholder, boards: [kitchen]}\n")
    monkeypatch.setenv("BOARD_CONFIG", str(cfg))
    monkeypatch.setenv("BOARD_DATA", str(tmp_path / "data"))
    import app
    importlib.reload(app)
    with pytest.raises(ValueError):
        with TestClient(app.api_app):
            pass


def test_eink_png(clients):
    import io

    from PIL import Image

    _, api, disp = clients
    api.put("/api/boards/desk/cards/a", headers=auth("sleeper"),
            json={"title": "Lineup", "items": ["A", "B"], "priority": 2})
    r = disp.get("/b/desk/eink.png")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/png"
    assert r.headers["cache-control"] == "no-store"
    img = Image.open(io.BytesIO(r.content))
    assert img.size == (800, 480)
    assert set(img.getextrema()) <= {0, 255}  # black and white only
    assert len(r.content) < 65536  # fits the panel's download buffer in one go
    inverted = Image.open(io.BytesIO(disp.get("/b/desk/eink.png?invert=true").content))
    assert inverted.getpixel((5, 5)) == 0 and img.getpixel((5, 5)) == 255
    assert disp.get("/b/nope/eink.png").status_code == 404


def test_eink_empty_and_crowded_boards_render():
    from datetime import datetime, timezone

    import eink

    now = datetime(2026, 12, 18, 22, 0, tzinfo=timezone.utc)
    assert eink.render("kitchen", [], now).startswith(b"\x89PNG")
    many = [{"title": "T" * 120, "body": "word " * 200 + "x" * 300, "items": ["y" * 120] * 12,
             "priority": i % 3, "source": "muse", "updated_at": now.isoformat()}
            for i in range(12)]
    assert eink.render("desk", many, now).startswith(b"\x89PNG")


def test_wrap_breaks_words_longer_than_a_line():
    import eink

    font = eink._font(17)
    lines = eink._wrap("a " + "z" * 200, font, 200)
    assert all(eink._width(line, font) <= 200 for line in lines)
