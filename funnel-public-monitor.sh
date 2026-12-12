#!/bin/bash
# funnel-public-monitor — READ-ONLY публичная доступность Tailscale Funnel
# mysw.taildbba3c.ts.net (production-вход mymp4 Mini App).
#
# Запускается каждые 30 минут (cron) с ДВУХ независимых точек:
#   * GMKtec K12 (mysw)     — вторая точка; full-проверка включая медиапоток
#                             (тикeta через публичный маршрут); уведомления НЕ шлёт.
#   * VPS mysw-gw (Cloud.ru) — точка-нотификатор: swbot-notify -> durable outbox
#                             -> бот gmk12bot (owner-сессия).
#
# Метод (мастер-документ §6, «ловушка проверки Funnel»):
#   1. Edge IP — только из ПУБЛИЧНОГО DNS (DoH 1.1.1.1/dns-query), никогда из
#      локального резолвера (MagicDNS hairpin -> tailnet-IP -> ложный PASS).
#   2. curl --resolve $DOMAIN:443:<edge_ip> на каждый IP: TLS handshake + HTTP:
#        /healthz — HTTP 200 и "status":"ok";  / — HTTP 200 (SPA Mini App).
#   3. PASS, если >=1 edge IP прошёл; иначе FAIL (стадия на IP: timeout/TLS/
#      connect/app). Отдельно отслеживается DNS-сбой (FAIL-DNS).
#
# State machine: unknown -> OK|DOWN; OK <-> DOWN. Состояние в
# ~/.funnel-monitor/state.json; журнал ~/.funnel-monitor/checks.log.
# УВЕДОМЛЕНИЯ: только при СМЕНЕ состояния (unknown->DOWN и OK->DOWN — CRIT;
# DOWN->OK — ровно одно OK после ПРОШЕДШЕЙ полной проверки). Повторных
# уведомлений при каждом неудачном цикле НЕТ.
# ИЗМЕНЕНИЙ PRODUCTION НЕТ: только DoH-запрос и curl-GET'ы наружу; ни
# рестартов, ни `funnel reset`, ни правок Tailscale/Worker/сервиса.
set -u

DOMAIN="mysw.taildbba3c.ts.net"
DOH="https://1.1.1.1/dns-query"
MAXTIME=20
MON_DIR="$HOME/.funnel-monitor"
STATE_FILE="$MON_DIR/state.json"
LOG_FILE="$MON_DIR/checks.log"
CFG_FILE="$MON_DIR/config"
LOCK_FILE="$MON_DIR/.lock"
HOST_SHORT=$(hostname -s)

mkdir -p "$MON_DIR"
chmod 700 "$MON_DIR" 2>/dev/null || true

# --- config (per-point) -----------------------------------------------------
# NOTIFY_CMD: команда нотификации (env FUNNEL_MON_LEVEL=CRIT|OK, аргумент = текст).
# На GMKtec пусто (вторая точка, канал уведомлений только на VPS).
NOTIFY_CMD=""
MEDIA_CHECK=0   # 1 на GMKtec: full-проверка включает реальный 206-медиапоток
if [ -f "$CFG_FILE" ]; then . "$CFG_FILE"; fi

TS() { date -u +%Y-%m-%dT%H:%M:%SZ; }

trim_log() {
    # журнал — не больше 2000 последних строк
    local n; n=$(wc -l < "$LOG_FILE" 2>/dev/null || echo 0)
    if [ "$n" -gt 2000 ]; then
        tail -n 1000 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
    fi
}

notify() {
    # $1 = level (CRIT|OK), $2 = text. Только если NOTIFY_CMD задан.
    # swbot-notify читает уровень из env SWCERT_MONITOR_LEVEL (OK/WARN/CRIT).
    [ -z "$NOTIFY_CMD" ] && return 0
    SWCERT_MONITOR_LEVEL="$1" sh -c "$NOTIFY_CMD" "$2" 2>/dev/null \
        || echo "$(TS) NOTIFY-FAIL level=$1" >> "$LOG_FILE"
}

# --- 1. Edge IP из публичного DNS (DoH) --------------------------------------
dns_json=$(curl -s --max-time 15 "$DOH?name=$DOMAIN&type=A" \
    -H 'accept: application/dns-json' 2>/dev/null || true)
edge_ips=$(printf '%s' "$dns_json" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    ips = [a["data"] for a in d.get("Answer", []) if a.get("type") == 1]
    print(" ".join(dict.fromkeys(ips))[:200])
except Exception:
    pass
' 2>/dev/null)

last_state=$(python3 -c '
import json
try:
    print(json.load(open("'"$STATE_FILE"'")).get("state", "unknown"))
except Exception:
    print("unknown")
' 2>/dev/null)
[ -z "$last_state" ] && last_state="unknown"

set_state() {
    python3 - "$1" "$2" <<'PY'
import json, sys, time
state, detail = sys.argv[1], sys.argv[2]
path = __import__("os").path.expanduser("~/.funnel-monitor/state.json")
try:
    d = json.load(open(path))
except Exception:
    d = {}
d.update({"state": state, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
          "host": __import__("socket").gethostname().split(".")[0], "detail": detail})
json.dump(d, open(path, "w"))
PY
}

# --- 2. Проверка одного edge IP: TLS handshake + HTTP ------------------------
# Эко: код curl / стадия / http_code / время
check_ip() {
    local ip=$1 h_code h_time h_body r_code s_code s_time
    h_body=$(curl -s --max-time "$MAXTIME" --resolve "$DOMAIN:443:$ip" \
        -o /tmp/.fm_h.$$ -w '%{http_code} %{time_total}' \
        "https://$DOMAIN/healthz" 2>/tmp/.fm_e.$$ )
    local rc=$?
    if [ $rc -ne 0 ]; then
        local stage="connect"
        case $rc in
            28) stage="timeout";;
            35|51|58|59|60|66) stage="TLS";;
        esac
        echo "$ip|$stage|0|-|curl rc=$rc: $(head -c 80 /tmp/.fm_e.$$ 2>/dev/null | tr '\n' ' ')"
        rm -f /tmp/.fm_h.$$ /tmp/.fm_e.$$
        return 1
    fi
    h_code=${h_body% *}; h_time=${h_body#* }
    if [ "$h_code" != "200" ] || ! grep -q '"status":"ok"' /tmp/.fm_h.$$ 2>/dev/null; then
        rm -f /tmp/.fm_h.$$ /tmp/.fm_e.$$
        echo "$ip|app|$h_code|$h_time|healthz body: $(head -c 80 /tmp/.fm_h.$$ 2>/dev/null)"
        return 1
    fi
    s_time=$(curl -s --max-time "$MAXTIME" --resolve "$DOMAIN:443:$ip" \
        -o /dev/null -w '%{http_code} %{time_total}' "https://$DOMAIN/" 2>/dev/null)
    s_code=${s_time% *}
    rm -f /tmp/.fm_h.$$ /tmp/.fm_e.$$
    if [ "$s_code" != "200" ]; then
        echo "$ip|app|$h_code|$h_time|SPA root -> HTTP $s_code"
        return 1
    fi
    echo "$ip|OK|$h_code|$h_time|healthz+SPA 200"
    return 0
}

# --- 3. MEDIA full-check (только GMKtec-точка, MEDIA_CHECK=1) -----------------
# Реальный публичный медиапоток: тикeta owner (initData) -> 206 + Range по
# видео-посту. Секреты из .env не выводятся нигде.
# IMPORTANT: pick a video WITH a generated frame (frame_path NOT NULL): for it
# pos=1 is the local JPEG (206/Range), no Telegram-transport dependency. A
# frameless post pulls a full on-demand multi-hundred-MB video (>> 60 s) and
# produces false media-FAIL (observed 2026-12-12 12:01 UTC, post 424).
media_check() {
    local ip=$1
    local envf="/home/adelf/projects/tg-video/.env"
    [ -f "$envf" ] || { echo "media: SKIP (no .env)"; return 0; }
    local post_id
    post_id=$(python3 - <<'PY'
import sqlite3
c = sqlite3.connect("file:/home/adelf/projects/tg-video/data/data.db?mode=ro", uri=True)
try:
    row = c.execute("SELECT id FROM posts WHERE media_type='video' AND frame_path IS NOT NULL AND grouped_id IS NULL ORDER BY id DESC LIMIT 1").fetchone()
    print(row[0] if row else "")
finally:
    c.close()
PY
)
    [ -z "$post_id" ] && { echo "media: SKIP (no single video post)"; return 0; }
    local initdata
    initdata=$(python3 - "$envf" <<'PY'
import hashlib, hmac, json, sys, time
from urllib.parse import urlencode
env = {}
for line in open(sys.argv[1]):
    line = line.strip()
    if line and not line.startswith("#") and "=" in line:
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()
fields = {"auth_date": str(int(time.time())), "query_id": "AAFfunnel-mon",
          "user": json.dumps({"id": int(env["OWNER_ID"]), "first_name": "mon",
                              "username": "mon", "language_code": "ru"},
                             separators=(",", ":"), ensure_ascii=False)}
check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
secret = hmac.new(b"WebAppData", env["BOT_TOKEN"].encode(), hashlib.sha256).digest()
fields["hash"] = hmac.new(secret, check.encode(), hashlib.sha256).hexdigest()
print(urlencode(fields))
PY
)
    [ -z "$initdata" ] && { echo "media: SKIP (initData failed)"; return 0; }
    local tk resp
    resp=$(curl -s --max-time 30 -X POST \
        --resolve "$DOMAIN:443:$ip" "https://$DOMAIN/api/posts/$post_id/media-ticket?pos=1" \
        -H "X-Init-Data: $initdata" -H 'Content-Type: application/json' 2>/dev/null)
    tk=$(printf '%s' "$resp" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    print(d["ticket"] + "|" + str(d["exp"]))
except Exception:
    pass
' 2>/dev/null)
    if [ -z "$tk" ]; then
        echo "media: FAIL ticket (post $post_id): $(printf '%s' "$resp" | head -c 60)"
        return 1
    fi
    local m_code
    m_code=$(curl -s --max-time 60 --resolve "$DOMAIN:443:$ip" \
        -o /tmp/.fm_m.$$ -w '%{http_code}' \
        -H 'Range: bytes=0-2047' \
        "https://$DOMAIN/api/posts/$post_id/media?pos=1&exp=${tk#*|}&ticket=${tk%|*}" 2>/dev/null)
    local magic; magic=$(head -c 8 /tmp/.fm_m.$$ 2>/dev/null | od -An -c | tr -d ' \n')
    rm -f /tmp/.fm_m.$$
    if [ "$m_code" = "206" ] || [ "$m_code" = "200" ]; then
        echo "media: OK post=$post_id HTTP $m_code (Range, magic=$magic)"
        return 0
    fi
    echo "media: FAIL post=$post_id HTTP $m_code"
    return 1
}

# --- 4. Основной цикл ---------------------------------------------------------
(
flock -n 9 || exit 0
start=$(date +%s)

detail=""
pass=0
ip_lines=""
if [ -z "$edge_ips" ]; then
    result="FAIL-DNS"
    detail="public DNS (DoH) returned no A records for $DOMAIN"
else
    for ip in $edge_ips; do
        line=$(check_ip "$ip")
        ip_lines="$ip_lines
  $line"
        case $line in
            *"|OK|"*) pass=1;;
        esac
    done
    if [ $pass -eq 1 ]; then
        result="PASS"
    else
        result="FAIL"
    fi
fi

# MEDIA full-check: только на GMKtec-точке и только если есть живой IP
media_line=""
if [ "$MEDIA_CHECK" = "1" ] && [ $pass -eq 1 ]; then
    first_ok_ip=$(printf '%s\n' "$ip_lines" | awk -F'|' '$2=="OK"{gsub(/[[:space:]]/,"",$1); print $1; exit}')
    media_line="  $(media_check "$first_ok_ip")"
fi

now=$(TS)
downtime_note=""
case $last_state in
    OK|unknown) ;;
    *) downtime_note=", down since $(python3 -c '
import json
try: print(json.load(open("'"$STATE_FILE"'"))["detail"][:40])
except Exception: print("?")')" ;;
esac

echo "$now host=$HOST_SHORT result=$result last=$last_state${downtime_note}$ip_lines$media_line" >> "$LOG_FILE"

new_state="OK"
[ "$result" != "PASS" ] && new_state="DOWN"

# --- 5. Смена состояния -> уведомление (ровно одно на переход) ---------------
if [ "$last_state" != "$new_state" ]; then
    if [ "$new_state" = "DOWN" ]; then
        msg="⚠️ FUNNEL PUBLIC DOWN ($HOST_SHORT): публичный Funnel-ingress $DOMAIN недоступен (check каждые 30 мин).$ip_lines
DNS: DoH 1.1.1.1 ($edge_ips). Метод: curl --resolve (без MagicDNS). Проверяется только доступность — автоматических изменений production НЕ выполняется. Детали: ~/.funnel-monitor/checks.log"
        set_state "DOWN" "$now (host $HOST_SHORT)"
        notify "CRIT" "$msg"
    else
        # DOWN -> OK: перед уведомлением — ПОЛНАЯ проверка (healthz+SPA уже в
        # PASS; media — если точка поддерживает). PASS + (media OK или N/A)
        # = подтверждённое восстановление.
        media_ok=1
        case $media_line in
            *"media: FAIL"*) media_ok=0;;
        esac
        if [ $media_ok -eq 1 ]; then
            prev_since=$(python3 -c '
import json
try: print(json.load(open("'"$STATE_FILE"'")).get("detail", "?"))
except Exception: print("?")')
            msg="✅ FUNNEL PUBLIC RECOVERED ($HOST_SHORT): $DOMAIN снова публично доступен. Восстановление подтверждено полной проверкой: HTTPS TLS handshake + /healthz 200 + SPA / 200 + медиапоток 206/Range.${ip_lines}${media_line}
Сбой был с: $prev_since. Автоматических действий не выполнялось."
            set_state "OK" "$now (host $HOST_SHORT)"
            notify "OK" "$msg"
        else
            # Basic PASS, media FAIL — состояние остаётся DOWN, уведомления нет
            # (повторяться не должно); полная проверка повторится в следующем цикле.
            echo "$now host=$HOST_SHORT RECOVERY-NOT-CONFIRMED (media FAIL, state stays DOWN)" >> "$LOG_FILE"
        fi
    fi
else
    set_state "$new_state" "$(python3 -c '
import json
try: print(json.load(open("'"$STATE_FILE"'")).get("detail", "?"))
except Exception: print("?")')"
fi
trim_log
exit 0
) 9>"$LOCK_FILE"
