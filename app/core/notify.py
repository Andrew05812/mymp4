"""Notifications: deduplicated, cooldown-guarded alerts to the owner.

Does not spam on every successful delivery. A problem key triggers one alert;
while it persists, repeats are suppressed until the cooldown elapses. When the
problem clears, a recovery alert is sent once.
"""
from __future__ import annotations

import time

INFO = "INFO"
WARNING = "WARNING"
ERROR = "ERROR"
CRITICAL = "CRITICAL"


class AlertCenter:
    def __init__(self, *, cooldown: float = 1800.0, now_fn=time.time):
        self.cooldown = cooldown
        self._now = now_fn
        self._sent: dict[str, float] = {}     # key -> last sent time
        self._active: dict[str, bool] = {}    # key -> still in problem state

    def _now_ts(self):
        return self._now()

    def _due(self, key: str) -> bool:
        last = self._sent.get(key)
        return last is None or (self._now_ts() - last) >= self.cooldown

    def should_send(self, key: str) -> bool:
        """Return True if a NEW alert for this problem should be sent now."""
        if not self._active.get(key):
            return True  # first time
        return self._due(key)

    def mark_sent(self, key: str) -> None:
        self._sent[key] = self._now_ts()
        self._active[key] = True

    def mark_ok(self, key: str) -> None:
        """Clear the problem state; if it was active, a recovery is due."""
        was_active = self._active.get(key, False)
        self._active[key] = False
        return was_active

    def recovery_due(self, key: str) -> bool:
        return self._active.get(key) is False and key in self._sent

    def record_recovered(self, key: str) -> None:
        self._active[key] = False
        self._sent.pop(key, None)


def evaluate(events, queue, *, database=None, pause_store=None,
             source_cache=None, min_free_mb=2000, backup_max_age=90000) -> list[dict]:
    """Return current system issues as [{key, severity, text}, ...]."""
    issues = []
    c = queue.counts()
    now = time.time()
    if c["pending"] > 0 and c["processing"] == 0 and c["sending"] == 0:
        # pending work but nothing being processed -> possible stall
        issues.append({"key": "queue_stalled", "severity": WARNING,
                       "text": f"Очередь не обрабатывается: pending={c['pending']}"})
    if c["delivery_unknown"] > 0:
        issues.append({"key": "delivery_unknown", "severity": ERROR,
                       "text": f"Неопределённые доставки: {c['delivery_unknown']}"})
    if c["dead_letter"] > 0:
        issues.append({"key": "dead_letter", "severity": ERROR,
                       "text": f"Dead-letter задач: {c['dead_letter']}"})
    # repeated recent delivery errors
    errs = events.count(since=now - 1800,
                        etype="video.delivery_failed") if events else 0
    if errs >= 3:
        issues.append({"key": "delivery_errors", "severity": ERROR,
                       "text": f"Много ошибок доставки за 30м: {errs}"})
    # disk space
    try:
        import shutil
        free_mb = shutil.disk_usage("/home/adelf").free // (1024 * 1024)
        if free_mb < min_free_mb:
            issues.append({"key": "disk_low", "severity": CRITICAL,
                           "text": f"Мало места: {free_mb} МБ"})
    except Exception:
        pass
    # stale backup
    if database is not None:
        from app.core import backup as backupmod
        info = backupmod.backup_info(database)
        latest = info.get("latest")
        if latest and (now - latest["mtime"]) > backup_max_age:
            issues.append({"key": "backup_stale", "severity": WARNING,
                           "text": "Резервная копия устарела"})
        elif not latest:
            issues.append({"key": "backup_missing", "severity": ERROR,
                           "text": "Резервные копии отсутствуют"})
    # source access lost
    if pause_store is not None and source_cache is not None:
        from app.core import monitoring as mon
        health = mon.source_health(database, events, pause_store, source_cache.get())
        lost = [h for h in health if h["status"] == mon.ST_ACCESS_LOST]
        if lost:
            issues.append({"key": "source_access_lost", "severity": ERROR,
                           "text": f"Потеря доступа к {len(lost)} источникам"})
    return issues




async def send_message(client, chat_id: int, text: str) -> bool:
    """Send a notification via the Telethon user session (MTProto/MTProxy).

    api.telegram.org (Bot API) is not reachable from this network, so alerts
    are delivered through the already-connected MTProto client.
    """
    try:
        await client.send_message(chat_id, text)
        return True
    except Exception:
        return False


def send_telegram(token: str, chat_id: int, text: str) -> bool:
    """Send a message via the Telegram Bot API using stdlib urllib."""
    import json as _json
    import urllib.request
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = _json.dumps({"chat_id": chat_id, "text": text,
                        "parse_mode": "HTML"}).encode()
    req = urllib.request.Request(url, data=data,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status == 200
    except Exception:
        return False


async def monitor_loop(*, events, queue, client, owner_id, interval=900.0,
                       evaluate_fn=None, alert_center=None,
                       database=None, pause_store=None, source_cache=None):
    """Periodically evaluate system health and send alerts to the owner."""
    center = alert_center or AlertCenter(cooldown=interval * 2)
    eval_fn = evaluate_fn or (lambda: evaluate(events, queue, database=database,
                                               pause_store=pause_store,
                                               source_cache=source_cache))
    import asyncio
    while True:
        try:
            issues = eval_fn()
            keys_now = {i["key"] for i in issues}
            # send recovery for resolved problems
            for key in list(center._active.keys()):
                if key not in keys_now and center.recovery_due(key):
                    if await send_message(client, owner_id,
                                          f"✅ Восстановлено: {key}"):
                        center.record_recovered(key)
            # send new/repeated alerts respecting cooldown
            for issue in issues:
                key = issue["key"]
                if center.should_send(key):
                    text = f"⚠️ {issue['severity']} · {issue['text']}"
                    ok = await send_message(client, owner_id, text)
                    if ok:
                        center.mark_sent(key)
        except asyncio.CancelledError:
            raise
        except Exception:
            pass
        await asyncio.sleep(interval)
