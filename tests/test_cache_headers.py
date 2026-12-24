"""Cache-Control contract for the Mini App shell and its assets.

Regression: index.html already versions every asset with ?v=, but the origin sent
no Cache-Control at all. The Cloudflare edge then applied heuristic caching to
*.js/*.css and kept serving the previous build after a deploy, so a fresh
index.html asked for new code and got old code under a fresh URL.
"""
from __future__ import annotations

from fastapi.testclient import TestClient

from app.api import build_app


def _app(tmp_path):
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "ui-ops.js").write_text("var a = 1;\n", encoding="utf-8")
    (tmp_path / "index.html").write_text("<!doctype html><title>t</title>", encoding="utf-8")
    class _Tg:
        def is_connected(self):
            return True

    return build_app(database=None, auth=None, tg_client=_Tg(), root_dir=tmp_path)


def test_shell_and_assets_are_not_cached_heuristically(tmp_path):
    client = TestClient(_app(tmp_path))

    shell = client.get("/")
    assert shell.status_code == 200
    assert shell.headers["cache-control"] == "no-store"

    asset = client.get("/static/ui-ops.js")
    assert asset.status_code == 200
    # 3.15.6: versioned assets (?v= in index.html) are now cached for 7 days
    # — the version tag IS the cache key, so a deploy can never pin a stale
    # build. The test_3156_cache_guard test enforces the ?v= discipline.
    assert asset.headers["cache-control"] == "public, max-age=604800, immutable"

    # Health probes stay free of no-store so monitoring can reuse responses.
    health = client.get("/healthz")
    assert health.status_code in (200, 500)
    assert "no-store" not in health.headers.get("cache-control", "")
