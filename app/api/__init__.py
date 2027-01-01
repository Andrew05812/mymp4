"""HTTP API layer for tg-video (FastAPI app factory).

OpenAPI/docs are disabled to avoid leaking the internal API surface on the
public Funnel. The app factory accepts injected database, auth and telegram
client so tests run against a temp DB and a fake client.
"""
from __future__ import annotations

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field


class CategoryIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    topic_id: int = Field(gt=0)
    min_seconds: int = Field(default=30, ge=0, le=86400)


class AssignIn(BaseModel):
    channel_id: int | None = None
    channel_ids: list[int] | None = None
    category_id: int | None = None


class ArchiveIn(BaseModel):
    channel_ids: list[int]
    archived: bool = True


def build_app(*, database, auth, tg_client, root_dir=None, source_cache=None,
                refresher=None, avatar_cache=None, events=None, queue=None,
                pause_store=None, rule_resolver=None, db_lock=None,
                post_store=None, access=None, account_store=None,
                account_manager=None,
                frame_dir=None, auth_required=False, target_chat=None,
                media_ticket_key=None, intake_store=None, intake_readd=None,
                catchup_handle=None):
    app = FastAPI(title="tg-video", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def cache_policy(request: Request, call_next):
        # 3.15.6 (owner: «многое долго грузится»): every asset URL in
        # index.html carries ?v=<release>, and the query string is part of
        # the cache key (browser AND Cloudflare edge). Long-lived caching on
        # /static/* is therefore safe: a deploy bumps ?v and everyone gets
        # the new URL — measured before: 8 assets x a full Worker→Funnel→
        # origin round-trip on EVERY open (~1.4 s each on a bad day).
        # The `no-cache` revalidation policy forced exactly that round trip
        # every single time. index.html itself stays uncacheable — it is the
        # document that points at the versioned URLs.
        response = await call_next(request)
        path = request.url.path
        if path.startswith("/static/"):
            response.headers.setdefault("Cache-Control",
                                        "public, max-age=604800, immutable")
        elif path != "/healthz":
            response.headers.setdefault("Cache-Control", "no-store")
        return response

    def auth_dep(x_init_data: str = Header(default="", alias="X-Init-Data")):
        auth.verify(x_init_data)
        # Same password gate as the ops endpoints (ops.py): with AUTH_REQUIRED
        # on, a valid WebApp signature alone is NOT enough — the Telegram user
        # must also hold a valid access grant. Without this, /api/state and the
        # main management routes bypass the password gate entirely (a real
        # bypass that is especially dangerous in multi-user mode).
        if auth_required and access is not None:
            import json as _json
            from urllib.parse import parse_qsl as _pql
            try:
                _pairs = dict(_pql(x_init_data, keep_blank_values=True, strict_parsing=True))
                _uid = int(_json.loads(_pairs["user"])["id"])
            except Exception:
                raise HTTPException(status_code=401, detail="invalid init data")
            if not access.is_access_granted(_uid):
                raise HTTPException(status_code=403, detail="access expired or not granted")

    @app.post("/api/sources/{channel_id}/retry-invite",
              dependencies=[Depends(auth_dep)])
    def retry_invite(channel_id: int):
        """3.18.0: owner-triggered re-probe of a private source's invite
        link. Clears a recorded permanent failure (the channel owner MAY
        have enabled export since) and resolves in the background; the
        state endpoint starts serving the link once it exists."""
        clear_invite_fail(channel_id)
        _schedule_invite(channel_id)
        return {"ok": True, "started": True}

    @app.get("/healthz")
    async def healthz():
        conn = tg_client.is_connected()
        if hasattr(conn, "__await__"):
            conn = await conn
        return {"status": "ok", "telegram_connected": bool(conn)}

    @app.get("/api/state", dependencies=[Depends(auth_dep)])
    async def state():
        from app.core import frames as _frames
        # Refresh the dialog cache on demand so both bots always see the same,
        # current source list (not 0 sources just because the cache is cold).
        if source_cache is not None and refresher is not None and source_cache.is_stale():
            import contextlib
            with contextlib.suppress(Exception):
                await refresher()
        cats = database.list_categories()
        assigns = database.all_assignments()
        archived = database.archived_set()
        # 3.10.1 closeout: surface the live Telegram connectivity to the Mini
        # App (the frontend's connection pill already consumes `telegram`;
        # without this field it always showed «онлайн», hiding degraded mode).
        _tg_conn = tg_client.is_connected()
        if hasattr(_tg_conn, "__await__"):
            _tg_conn = await _tg_conn
        try:
            src_rows = database.all_sources()
        except AttributeError:
            src_rows = {cid: {"category_id": cid, "account_id": None} for cid in assigns}
        cached = source_cache.get() if source_cache else []
        items = []
        seen = set()
        for src in cached:
            d = src.to_dict()
            d["category_id"] = assigns.get(src.id)
            d["archived"] = src.id in archived
            d["account_id"] = (src_rows.get(src.id) or {}).get("account_id")
            # FR-11 (product-completion): surface the FULL source_accounts map —
            # every reading account that has seen this channel (media fallback
            # candidates), not only the currently assigned one.
            try:
                d["readable_accounts"] = database.accounts_for_channel(src.id)
            except Exception:
                d["readable_accounts"] = []
            d["live"] = True  # this account's client currently sees it
            items.append(d)
            seen.add(src.id)
        # Unified catalog (§6.2): every CONFIGURED source must appear, even if
        # the primary client can no longer see it (e.g. it left the primary's
        # dialogs, or it is served by a secondary account). These are flagged
        # live=False so the UI can show them (with a note) instead of hiding
        # them -- no source is ever silently lost.
        for cid, meta in src_rows.items():
            if cid in seen:
                continue
            try:
                _readers = database.accounts_for_channel(cid)
            except Exception:
                _readers = []
            items.append({"id": cid, "title": None, "username": None, "kind": None,
                          "members": None, "category_id": meta.get("category_id"),
                          "archived": cid in archived,
                          "account_id": meta.get("account_id"), "live": False,
                          "readable_accounts": _readers})
        return {"categories": cats, "sources": _with_open_links(items),
                "telegram": bool(_tg_conn),
                # 3.7.5 §9: FFmpeg is a documented prerequisite for video frames.
                # Surfaced here so the Mini App can show a visible warning when
                # it's missing (frame thumbnails unavailable; everything else works).
                "ffmpeg_available": _frames.find_ffmpeg() is not None}

    def _with_open_links(items: list[dict]) -> list[dict]:
        # 3.15.9 (owner: «во вкладке источники при нажатии на источник —
        # в сам источник не переходит»): EVERY source row carries an
        # openable link — t.me/<username> for public, the member-only
        # t.me/c/<internal> form for private channels/groups. Older
        # builds left private rows deliberately link-less; the owner
        # clicks them and nothing happens.
        # 3.16.4 (owner: «надпись появляется, но источник не открывается»):
        # t.me/c/<id> opens ONLY for MEMBERS — the owner is not a member,
        # so nothing happens on his client (the backend probes could never
        # reproduce it: the reading accounts ARE members). A reading
        # account can EXPORT an invite link (t.me/+hash) that opens for
        # ANYONE. Resolved once per channel via the reading accounts, the
        # result is persisted in settings and served from cache; resolution
        # runs in the BACKGROUND so /api/state never waits on Telegram.
        from app.core import links as _links
        for it in items:
            cid = it.get("id")
            private = (isinstance(cid, int) and cid < 0 and not it.get("username"))
            if private:
                cached = _invite_cached(cid)
                if cached:
                    it["open_link"] = cached
                    it["open_link_kind"] = "invite"
                    continue
                # 3.18.0 (owner, 8th filing on private sources): a channel
                # whose owner FORBADE invite export can NEVER produce a
                # t.me/+hash link — the member-only t.me/c/ form silently
                # does nothing on the owner's client. Record the honest
                # reason and stop offering a dead link.
                if _invite_fail_cached(cid):
                    it["open_link"] = None
                    it["open_link_kind"] = "blocked"
                    it["open_block_reason"] = (
                        "Владелец канала запретил экспорт ссылки-приглашения — "
                        "канал откроется только участникам")
                    continue
                _schedule_invite(cid)
            if it.get("open_link") is None:
                it["open_link"] = _links.channel_link(
                    it.get("username"), it.get("id")).url
        return items

    def _invite_fail_cached(cid: int):
        """3.18.0: a PERMANENT export failure (e.g. ChatAdminRequired).
        Without this record every /api/state re-probe hammered Telegram for
        a link that can never appear."""
        try:
            v = database.get_setting("invite_fail:" + str(cid))
            return v or None
        except Exception:
            return None

    def clear_invite_fail(cid: int) -> None:
        """Retry hook (owner-triggered «проверить ссылку ещё раз»)."""
        try:
            database.conn.execute(
                "DELETE FROM settings WHERE key=?",
                ("invite_fail:" + str(cid),))
            database.conn.commit()
        except Exception:
            pass

    def _invite_cached(cid: int):
        try:
            v = database.get_setting("invite:" + str(cid))
            return v or None
        except Exception:
            return None

    _invite_bg_running: set = set()
    _invite_bg_tasks: set = set()  # task refs kept alive (RUF006)

    async def _resolve_invite(cid: int) -> None:
        """Best effort: export the invite link of ONE private channel
        through an account that can see it. Never raises."""
        import asyncio as _aio

        # exportChatInvite lives under MESSAGES in Telethon (prod caught
        # the wrong-module ImportError in the background task log).
        from telethon.tl.functions.messages import ExportChatInviteRequest
        from telethon.tl.types import PeerChannel
        try:
            if _invite_fail_cached(cid):
                return  # permanent failure already recorded — never hammer
        except Exception:
            pass
        try:
            accts = database.accounts_for_channel(cid) or []
        except Exception:
            accts = []
        clients = []
        if account_manager is not None:
            for aid in list(accts):
                try:
                    clients.append(account_manager.client_for(aid))
                except Exception:
                    continue
        if not clients and tg_client is not None:
            clients.append(tg_client)
        for c in clients:
            try:
                ent = await _aio.wait_for(c.get_entity(PeerChannel(cid)), 10)
                res = await _aio.wait_for(
                    c(ExportChatInviteRequest(ent)), 10)
                link = str(getattr(res, "link", "") or "").strip()
                if link:
                    if link.startswith("t.me/"):
                        link = "https://" + link
                    database.set_setting("invite:" + str(cid), link)
                    return
            except Exception as e:
                # 3.18.0: PERMANENT class — the channel owner forbade invite
                # export (ChatAdminRequiredError, prod probe 28.12: 3 of 6).
                # No retry will ever succeed; record it so the UI can be
                # honest instead of serving a dead t.me/c/ link.
                try:
                    from telethon.errors import ChatAdminRequiredError
                    if isinstance(e, ChatAdminRequiredError):
                        database.set_setting(
                            "invite_fail:" + str(cid), "export_denied")
                except Exception:
                    pass
                continue

    def _schedule_invite(cid: int) -> None:
        if cid in _invite_bg_running:
            return
        _invite_bg_running.add(cid)

        async def _run():
            try:
                await _resolve_invite(cid)
            finally:
                _invite_bg_running.discard(cid)

        try:
            import asyncio as _aio2
            _aio2.get_running_loop()  # must be inside a running loop
            t = _aio2.create_task(_run())
            _invite_bg_tasks.add(t)
            t.add_done_callback(_invite_bg_tasks.discard)
        except RuntimeError:
            _invite_bg_running.discard(cid)
        except Exception:
            _invite_bg_running.discard(cid)

    def _find_category_by_name(name: str, exclude_id: int | None = None) -> dict | None:
        """Case/space-insensitive lookup; duplicate names make UI selectors
        ambiguous, so the name is the category's user-facing identity (D6)."""
        norm = name.strip().casefold()
        for c in database.list_categories():
            if c["id"] != exclude_id and c["name"].strip().casefold() == norm:
                return c
        return None

    @app.post("/api/categories", dependencies=[Depends(auth_dep)])
    def add_category(cat: CategoryIn):
        if _find_category_by_name(cat.name) is not None:
            raise HTTPException(status_code=409,
                                detail="Категория с таким именем уже существует")
        cid = database.create_category(cat.name.strip(), cat.topic_id, cat.min_seconds)
        return {"ok": True, "id": cid}

    @app.put("/api/categories/{category_id}", dependencies=[Depends(auth_dep)])
    def edit_category(category_id: int, cat: CategoryIn):
        dup = _find_category_by_name(cat.name, exclude_id=category_id)
        if dup is not None:
            raise HTTPException(status_code=409,
                                detail="Категория с таким именем уже существует")
        n = database.update_category(category_id, cat.name.strip(), cat.topic_id, cat.min_seconds)
        if n == 0:
            raise HTTPException(status_code=404, detail="category not found")
        return {"ok": True}

    @app.delete("/api/categories/{category_id}", dependencies=[Depends(auth_dep)])
    def delete_category(category_id: int):
        n = database.delete_category(category_id)
        if n == 0:
            raise HTTPException(status_code=404, detail="category not found")
        return {"ok": True}

    @app.post("/api/assign", dependencies=[Depends(auth_dep)])
    def assign(a: AssignIn):
        if a.channel_ids is not None:
            if a.category_id is None:
                database.bulk_unassign(a.channel_ids)
            else:
                try:
                    database.bulk_assign(a.channel_ids, a.category_id)
                except ValueError:
                    raise HTTPException(status_code=404, detail="category not found") from None
            return {"ok": True}
        if a.channel_id is None:
            raise HTTPException(status_code=400, detail="channel_id required")
        if a.category_id is None:
            database.unassign(a.channel_id)
        else:
            try:
                database.set_assignment(a.channel_id, a.category_id)
            except ValueError:
                raise HTTPException(status_code=404, detail="category not found") from None
        return {"ok": True}

    @app.post("/api/archive", dependencies=[Depends(auth_dep)])
    def archive(a: ArchiveIn):
        if not a.channel_ids:
            raise HTTPException(status_code=400, detail="channel_ids required")
        if a.archived:
            database.bulk_archive(a.channel_ids)
        else:
            database.bulk_restore(a.channel_ids)
        return {"ok": True, "archived": a.archived}

    @app.get("/api/refresh", dependencies=[Depends(auth_dep)])
    async def api_refresh():
        # Registered in the factory so every app instance (production, QA
        # fixture, tests) exposes the same surface the frontend relies on.
        if refresher is None:
            raise HTTPException(status_code=404, detail="refresh unavailable")
        count = await refresher()
        import time as _time
        return {"ok": True, "count": count, "updated": _time.time()}

    @app.get("/api/sources/{channel_id}/avatar", dependencies=[Depends(auth_dep)])
    async def source_avatar(channel_id: int):
        if avatar_cache is None:
            raise HTTPException(status_code=404, detail="avatars unavailable")
        path = await avatar_cache.ensure(tg_client, channel_id)
        if path is None:
            raise HTTPException(status_code=404, detail="no avatar")
        from fastapi.responses import FileResponse
        etag = f'"{channel_id}-{path.stat().st_mtime_ns}"'
        headers = {"ETag": etag, "Cache-Control": "public, max-age=86400"}
        return FileResponse(str(path), media_type="image/jpeg", headers=headers)

    if root_dir is not None:
        from fastapi.staticfiles import StaticFiles
        static_dir = root_dir / "static"
        if static_dir.is_dir():
            app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

        @app.get("/")
        def index():
            return FileResponse(root_dir / "index.html")

    if events is not None:
        from app.api import ops
        ops.register_ops(app, database=database, auth=auth, tg_client=tg_client,
                         events=events, queue=queue, pause_store=pause_store,
                         rule_resolver=rule_resolver, db_lock=db_lock,
                         source_cache=source_cache, refresher=refresher,
                         post_store=post_store, access=access,
                         account_store=account_store, account_manager=account_manager,
                         frame_dir=frame_dir,
                         auth_required=auth_required, target_chat=target_chat,
                         media_ticket_key=media_ticket_key,
                         intake_store=intake_store, intake_readd=intake_readd,
                         catchup_handle=catchup_handle)

    return app
