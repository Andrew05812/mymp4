"""3.10.0 FR-08 Topics E2E (in-process ASGI, fixture app, real /api/topics).

Covers the Topics contract WITHOUT live Telegram delivery: CRUD, routing-mode,
topic preview (the SAME evaluate() the send path uses), route preview, auth,
the duplicate-name guard, and history preservation (deleting a Topic never
touches posts / sent).

Run:  .venv/Scripts/python.exe tests/e2e/e2e_393_topics.py
"""
from __future__ import annotations

import asyncio
import os
import shutil
import sys
from pathlib import Path

_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _ROOT)
sys.path.insert(0, os.path.join(_ROOT, "tests", "e2e"))
import httpx                 # noqa: E402
import fixture_app as fx     # noqa: E402


def _flatten(cur: dict) -> dict:
    """GET returns policy nested; the PATCH body is flat (TopicIn). Mirror the UI."""
    p = cur.get("policy", {}) or {}
    return {
        "name": cur["name"], "enabled": cur.get("enabled", True),
        "chat_id": cur.get("chat_id"), "topic_id": cur.get("topic_id"),
        "priority": cur.get("priority", 0),
        "source_ids": cur.get("source_ids", []), "category_ids": cur.get("category_ids", []),
        "allow_video": p.get("allow_video"), "allow_video_note": p.get("allow_video_note"),
        "allow_animation": p.get("allow_animation"), "allow_photo": p.get("allow_photo"),
        "allow_document": p.get("allow_document"), "allow_album": p.get("allow_album"),
        "min_duration": p.get("min_duration"), "max_duration": p.get("max_duration"),
        "min_size": p.get("min_size"), "max_size": p.get("max_size"),
        "min_resolution": p.get("min_resolution"), "max_resolution": p.get("max_resolution"),
        "include_keywords": p.get("include_keywords"), "exclude_keywords": p.get("exclude_keywords"),
        "keyword_mode": p.get("keyword_mode"), "caption_mode": p.get("caption_mode"),
        "caption_template": p.get("caption_template"),
    }


async def main() -> int:
    workdir = Path(".e2e393")
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    app = fx.make_app(workdir)
    headers = {"X-Init-Data": fx.init_data()}
    t = httpx.ASGITransport(app=app)
    fails = []

    def check(name, cond, detail=""):
        print(f"  {'PASS' if cond else 'FAIL'}  {name}"
              + (f"  [{detail}]" if detail else ""))
        if not cond:
            fails.append(name)

    async with httpx.AsyncClient(transport=t, base_url="http://t") as c:
        posts = (await c.get("/api/posts", headers=headers)).json()["posts"]
        posts_before = len(posts)
        post = posts[0]
        post_id = post["id"]
        source_id = post["source_id"]

        # 0. auth guard
        r = await c.get("/api/topics")
        check("no-auth /api/topics -> 401", r.status_code == 401, f"got {r.status_code}")

        # 1. initial state: legacy + empty
        d = (await c.get("/api/topics", headers=headers)).json()
        check("initial routing_mode legacy",
              d.get("routing_mode") == "legacy", str(d.get("routing_mode")))
        check("initial no topics", d.get("topics") == [],
              f"got {len(d.get('topics', []))}")

        # 2. create
        body = {"name": "Демо видео", "enabled": True, "chat_id": -100123,
                "topic_id": 7, "priority": 1, "source_ids": [source_id],
                "category_ids": [], "allow_video": True, "allow_photo": False,
                "min_duration": 30, "caption_mode": "original"}
        r = await c.post("/api/topics", headers=headers, json=body)
        check("create topic 200", r.status_code in (200, 201),
              f"got {r.status_code} {r.text[:80]}")
        tid = r.json().get("id")
        check("create returns id", tid is not None, str(r.json()))

        r2 = await c.post("/api/topics", headers=headers, json=body)
        check("duplicate name -> 409", r2.status_code == 409, f"got {r2.status_code}")

        # 3. list + get
        d = (await c.get("/api/topics", headers=headers)).json()
        check("list has 1 topic", len(d["topics"]) == 1, f"got {len(d['topics'])}")
        g = (await c.get(f"/api/topics/{tid}", headers=headers)).json()
        check("get topic name", g.get("name") == "Демо видео", str(g.get("name")))
        check("get topic policy allow_photo False",
              g.get("policy", {}).get("allow_photo") is False,
              str(g.get("policy", {}).get("allow_photo")))

        # 4. preview uses the SAME evaluate() as the send path
        pv = (await c.post(f"/api/topics/{tid}/preview", headers=headers,
                           json={"media_type": "video", "text": "hello",
                                 "meta": {"duration": 120}})).json()
        check("preview: video accepted", pv.get("compatible") is True, str(pv))
        pv2 = (await c.post(f"/api/topics/{tid}/preview", headers=headers,
                            json={"media_type": "photo", "text": "",
                                  "meta": {}})).json()
        check("preview: photo rejected", pv2.get("compatible") is False,
              str(pv2.get("reason")))

        # 5. route preview for a concrete post
        rp = (await c.post("/api/topics/route-preview", headers=headers,
                           json={"post_id": post_id})).json()
        check("route-preview: same post", rp.get("post_id") == post_id,
              str(rp.get("post_id")))
        check("route-preview: shape (route+destinations)",
              "route" in rp and "destinations" in rp, str(sorted(rp.keys())))

        # 6. patch (toggle enabled) — flatten the nested policy first
        cur = (await c.get(f"/api/topics/{tid}", headers=headers)).json()
        nb = _flatten(cur)
        nb["enabled"] = False
        r3 = await c.patch(f"/api/topics/{tid}", headers=headers, json=nb)
        check("patch 200", r3.status_code == 200, f"got {r3.status_code} {r3.text[:80]}")
        g2 = (await c.get(f"/api/topics/{tid}", headers=headers)).json()
        check("patch applied (disabled)", g2.get("enabled") is False,
              str(g2.get("enabled")))

        # 7. routing-mode switch + invalid value
        r4 = await c.put("/api/topics/routing-mode", headers=headers,
                         json={"routing_mode": "topics"})
        check("switch to topics 200", r4.status_code == 200,
              f"got {r4.status_code} {r4.text[:80]}")
        check("routing_mode now topics",
              (await c.get("/api/topics", headers=headers)).json().get("routing_mode")
              == "topics")
        r5 = await c.put("/api/topics/routing-mode", headers=headers,
                         json={"routing_mode": "bogus"})
        check("invalid mode -> 400", r5.status_code == 400, f"got {r5.status_code}")

        # 8. delete + history preserved
        r6 = await c.delete(f"/api/topics/{tid}", headers=headers)
        check("delete 200", r6.status_code == 200, f"got {r6.status_code}")
        d = (await c.get("/api/topics", headers=headers)).json()
        check("after delete: no topics", d.get("topics") == [],
              f"got {len(d.get('topics', []))}")
        posts_after = len((await c.get("/api/posts", headers=headers)).json()["posts"])
        check("history preserved (posts unchanged)",
              posts_before == posts_after, f"{posts_before} -> {posts_after}")

    total = len(fails)
    print(f"\nTopics E2E: {total} failed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
