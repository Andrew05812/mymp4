"""Operational API endpoints: event history, queue, pause, rules, monitoring,
settings, import/export, quick-add, backup info and admin audit."""
import json
import time

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query
from pydantic import BaseModel, Field

from app.core import importexport, rules as rulesmod


def register_ops(app, *, database, auth, tg_client, events=None, queue=None,
                 pause_store=None, rule_resolver=None, db_lock=None,
                 source_cache=None, refresher=None):
    """Register management routes on an existing FastAPI app."""

    def auth_dep(x_init_data: str = Header(default="", alias="X-Init-Data")):
        auth.verify(x_init_data)

    def locked(fn):
        def _w(*a, **k):
            if db_lock is not None:
                with db_lock:
                    return fn(*a, **k)
            return fn(*a, **k)
        return _w

    # -- event history ----------------------------------------------------
    @app.get("/api/events", dependencies=[Depends(auth_dep)])
    def list_events(etype: str | None = None, source_id: int | None = None,
                    status: str | None = None, q: str | None = None,
                    since: float | None = None, until: float | None = None,
                    limit: int = Query(50, ge=1, le=500),
                    offset: int = Query(0, ge=0)):
        items = events.query(etype=etype, source_id=source_id, status=status,
                             q=q, since=since, until=until, limit=limit,
                             offset=offset)
        total = events.count(etype=etype, source_id=source_id, status=status,
                             since=since, until=until)
        return {"items": items, "total": total, "limit": limit, "offset": offset}

    @app.get("/api/events/stats", dependencies=[Depends(auth_dep)])
    def event_stats():
        since24 = time.time() - 86400
        return {
            "types": events.distinct_types(),
            "last24h": events.count(since=since24),
            "errors24h": events.count(since=since24, status="error"),
            "source_events": events.count(),
        }

    @app.get("/api/events/types", dependencies=[Depends(auth_dep)])
    def event_types():
        return {"types": events.distinct_types()}

    # -- processing queue -------------------------------------------------
    @app.get("/api/queue", dependencies=[Depends(auth_dep)])
    def queue_view(status: str | None = None, limit: int = Query(50, ge=1, le=500),
                   offset: int = Query(0, ge=0)):
        return {"items": queue.list(status=status, limit=limit, offset=offset),
                "counts": queue.counts(), "paused": queue.is_paused()}

    @app.post("/api/queue/pause", dependencies=[Depends(auth_dep)])
    def queue_pause():
        queue.set_paused(True)
        return {"ok": True, "paused": True}

    @app.post("/api/queue/resume", dependencies=[Depends(auth_dep)])
    def queue_resume():
        queue.set_paused(False)
        return {"ok": True, "paused": False}

    class RetryIn(BaseModel):
        task_ids: list[int] | None = None

    @app.post("/api/queue/retry", dependencies=[Depends(auth_dep)])
    def queue_retry(r: RetryIn = Body(...)):
        if r.task_ids:
            n = queue.retry_many(r.task_ids)
        else:
            n = queue.retry_all()
        return {"ok": True, "retried": n}

    @app.post("/api/queue/{task_id}/retry", dependencies=[Depends(auth_dep)])
    def queue_retry_one(task_id: int):
        ok = queue.retry(task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="task not found or not retryable")
        return {"ok": True}

    @app.post("/api/queue/{task_id}/cancel", dependencies=[Depends(auth_dep)])
    def queue_cancel_one(task_id: int):
        ok = queue.cancel(task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="task not cancellable")
        return {"ok": True}

    @app.post("/api/queue/{task_id}/verify-retry", dependencies=[Depends(auth_dep)])
    def queue_verify_retry(task_id: int):
        """Operator confirms a delivery_unknown task may be retried."""
        ok = queue.verify_and_retry(task_id)
        if not ok:
            raise HTTPException(status_code=404, detail="task not retryable")
        return {"ok": True}

    # -- source pause -----------------------------------------------------
    class PauseIn(BaseModel):
        channel_ids: list[int] = Field(min_length=1)
        duration: str = "indefinite"   # indefinite|1h|6h|12h|24h|until

    def _resume_ts(duration: str) -> float | None:
        now = time.time()
        if duration == "1h":
            return now + 3600
        if duration == "6h":
            return now + 6 * 3600
        if duration == "12h":
            return now + 12 * 3600
        if duration == "24h":
            return now + 24 * 3600
        return None

    @app.post("/api/sources/pause", dependencies=[Depends(auth_dep)])
    def sources_pause(p: PauseIn = Body(...)):
        until = _resume_ts(p.duration)
        for cid in p.channel_ids:
            pause_store.pause(cid, until=until)
        return {"ok": True, "paused": len(p.channel_ids),
                "resume_at": until}

    @app.post("/api/sources/resume", dependencies=[Depends(auth_dep)])
    def sources_resume(p: PauseIn = Body(...)):
        for cid in p.channel_ids:
            pause_store.unpause(cid)
        return {"ok": True, "resumed": len(p.channel_ids)}

    @app.post("/api/sources/{channel_id}/pause", dependencies=[Depends(auth_dep)])
    def source_pause_one(channel_id: int, duration: str = "indefinite"):
        pause_store.pause(channel_id, until=_resume_ts(duration))
        return {"ok": True}

    @app.post("/api/sources/{channel_id}/resume", dependencies=[Depends(auth_dep)])
    def source_resume_one(channel_id: int):
        pause_store.unpause(channel_id)
        return {"ok": True}

    @app.get("/api/pauses", dependencies=[Depends(auth_dep)])
    def list_pauses():
        return {"paused": pause_store.list_paused()}

    # -- rules ------------------------------------------------------------
    class RulesIn(BaseModel):
        allow_video: bool | None = None
        allow_video_note: bool | None = None
        allow_animation: bool | None = None
        allow_photo: bool | None = None
        allow_document: bool | None = None
        allow_album: bool | None = None
        min_duration: int | None = None
        max_duration: int | None = None
        min_size: int | None = None
        max_size: int | None = None
        min_resolution: int | None = None
        max_resolution: int | None = None
        include_keywords: str | None = None
        exclude_keywords: str | None = None
        keyword_mode: str | None = None
        caption_mode: str | None = None
        caption_template: str | None = None
        inherit_rules: bool | None = None

    def _rules_payload(r: RulesIn) -> dict:
        return {k: v for k, v in r.model_dump().items() if v is not None}

    @app.get("/api/rules/source/{source_id}", dependencies=[Depends(auth_dep)])
    def get_source_rules(source_id: int):
        cfg = rule_resolver.effective(source_id, database.assignment_for(source_id))
        return {"source_id": source_id, "rules": cfg.to_dict()}

    @app.put("/api/rules/source/{source_id}", dependencies=[Depends(auth_dep)])
    def put_source_rules(source_id: int, r: RulesIn = Body(...)):
        rule_resolver.save_source_rules(source_id, _rules_payload(r))
        database.audit("rules.source.update", target=str(source_id), detail="source rules")
        return {"ok": True}

    @app.get("/api/rules/category/{category_id}", dependencies=[Depends(auth_dep)])
    def get_category_rules(category_id: int):
        return {"category_id": category_id,
                "rules": rule_resolver.category_partial(category_id)}

    @app.put("/api/rules/category/{category_id}", dependencies=[Depends(auth_dep)])
    def put_category_rules(category_id: int, r: RulesIn = Body(...)):
        rule_resolver.save_category_rules(category_id, _rules_payload(r))
        database.audit("rules.category.update", target=str(category_id))
        return {"ok": True}

    @app.get("/api/rules/global", dependencies=[Depends(auth_dep)])
    def get_global_rules():
        return {"rules": rule_resolver.global_config().to_dict()}

    @app.put("/api/rules/global", dependencies=[Depends(auth_dep)])
    def put_global_rules(r: RulesIn = Body(...)):
        for k, v in _rules_payload(r).items():
            if k in ("allow_video", "allow_video_note", "allow_animation",
                     "allow_photo", "allow_document", "allow_album"):
                v = "1" if v else "0"
            elif v is None:
                v = "null"
            database.set_setting("rule." + k, str(v))
        database.audit("rules.global.update")
        return {"ok": True}

    class PreviewIn(BaseModel):
        caption_mode: str = "keep"
        caption_template: str | None = None
        original: str = ""
        source_title: str = ""
        source_username: str = ""
        category: str = ""

    @app.post("/api/rules/preview", dependencies=[Depends(auth_dep)])
    def preview(p: PreviewIn = Body(...)):
        cfg = rulesmod.RuleConfig(caption_mode=p.caption_mode,
                                  caption_template=p.caption_template)
        vars_ = rulesmod.caption_vars(
            source_title=p.source_title, source_username=p.source_username,
            date="12.05.2026", time="10:30", original_caption=p.original,
            category=p.category, source_link="https://t.me/" + p.source_username)
        return {"preview": rulesmod.preview_caption(cfg, p.original, vars_)}

    # -- monitoring -------------------------------------------------------
    @app.get("/api/monitoring", dependencies=[Depends(auth_dep)])
    def monitoring():
        qcounts = queue.counts()
        sources_list = source_cache.get() if source_cache else []
        assigns = database.all_assignments()
        archived = database.archived_set()
        paused = pause_store.paused_set()
        cats = database.list_categories()
        cat_names = {c["id"]: c["name"] for c in cats}
        active = 0
        for s in sources_list:
            if s.id not in archived and s.id in assigns:
                active += 1
        return {
            "queue": qcounts,
            "sources": {
                "total": len(sources_list),
                "assigned": len([s for s in sources_list if s.id in assigns]),
                "active": active,
                "archived": len([s for s in sources_list if s.id in archived]),
                "paused": len(paused),
            },
            "categories": len(cats),
            "category_names": cat_names,
            "paused_ids": list(paused),
            "ts": time.time(),
        }

    # -- settings ---------------------------------------------------------
    class SettingsIn(BaseModel):
        queue_max_parallel: int | None = None
        queue_max_attempts: int | None = None
        ai_enabled: bool | None = None

    @app.get("/api/settings", dependencies=[Depends(auth_dep)])
    def get_settings():
        return {"settings": database.all_settings()}

    @app.put("/api/settings", dependencies=[Depends(auth_dep)])
    def put_settings(s: SettingsIn = Body(...)):
        if s.queue_max_parallel is not None:
            database.set_setting("queue_max_parallel", str(s.queue_max_parallel))
        if s.queue_max_attempts is not None:
            database.set_setting("queue_max_attempts", str(s.queue_max_attempts))
        if s.ai_enabled is not None:
            database.set_setting("ai_enabled", "1" if s.ai_enabled else "0")
        database.audit("settings.update")
        return {"ok": True}

    # -- export -----------------------------------------------------------
    @app.get("/api/export", dependencies=[Depends(auth_dep)])
    def export():
        return importexport.export_json(database, pause_store)

    @app.get("/api/export/csv", dependencies=[Depends(auth_dep)])
    def export_csv():
        from fastapi.responses import Response
        return Response(importexport.export_csv(database), media_type="text/csv",
                        headers={"Content-Disposition": "attachment; filename=sources.csv"})

    # -- import -----------------------------------------------------------
    @app.post("/api/import", dependencies=[Depends(auth_dep)])
    def do_import(payload: dict = Body(...)):
        try:
            if db_lock is not None:
                with db_lock:
                    result = importexport.apply_import(database, payload)
            else:
                result = importexport.apply_import(database, payload)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from None
        database.audit("import", detail=str(result))
        return result

    # -- quick add source -------------------------------------------------
    class AddSourceIn(BaseModel):
        ref: str = Field(min_length=1, max_length=200)

    @app.post("/api/add-source", dependencies=[Depends(auth_dep)])
    async def add_source(a: AddSourceIn = Body(...)):
        from app.core import quickadd
        result = await quickadd.resolve_and_add(
            tg_client, database, ref=a.ref, db_lock=db_lock)
        database.audit("source.add", target=result.get("title"))
        return result

    # -- backup -----------------------------------------------------------
    @app.get("/api/backup", dependencies=[Depends(auth_dep)])
    def backup_info():
        from app.core import backup
        return backup.backup_info(database)

    @app.post("/api/backup/create", dependencies=[Depends(auth_dep)])
    def backup_create():
        from app.core import backup
        database.audit("backup.create")
        return backup.create_backup()

    class RestoreIn(BaseModel):
        backup_path: str = Field(min_length=1)

    @app.post("/api/backup/restore", dependencies=[Depends(auth_dep)])
    def backup_restore(r: RestoreIn):
        from app.core import backup
        plan = backup.restore_plan(database, r.backup_path)
        database.audit("backup.restore.plan", target=r.backup_path)
        return plan

    # -- audit ------------------------------------------------------------
    @app.get("/api/audit", dependencies=[Depends(auth_dep)])
    def audit_log(limit: int = Query(100, ge=1, le=500)):
        return {"items": database.recent_audit(limit)}
