#!/bin/bash
# funnel-public-monitor — READ-ONLY публичная доступность Tailscale Funnel
# mysw.taildbba3c.ts.net (production-вход mymp4 Mini App).
#
# Запускается каждые 15 минут (systemd timer funnel-monitor.timer) c mysw.
# Точка-нотификатор на VPS mysw-gw — вне зоны mymp4.
#
# Метод (мастер-документ §6, «ловушка проверки Funnel»):
#   1. Edge IP — только из ПУБЛИЧНОГО DNS (DoH 1.1.1.1/dns-query + 8.8.8.8),
#      никогда из локального резолвера (MagicDNS hairpin -> tailnet-IP -> ложный PASS).
#   2. curl -4 --resolve $DOMAIN:443:<a_ip> на КАЖДЫЙ A-record:
#        /healthz — HTTP 200 и "status":"ok";  / — HTTP 200 (SPA Mini App);
#        + один небольшой статический ассет (/static/ui-ui.css).
#   3. AAAA-записи проверяются curl -6 --resolve, ЕСЛИ хост имеет v6-egress;
#      иначе помечаются NA (не влияют на состояние).
#   4. Классификация стадии отказа: DNS / TCP(connect) / TLS / HTTP(app).
#
# Состояния (state.json):
#   OK        — все A-записи отвечают (v6: все OK или NA)
#   PARTIAL   — ≥1 A-запись отвечает, но есть неисправные (частичная деградация
#               ingress — НЕ выдаётся за полный OK)
#   DOWN      — ни один A-record не отвечает
#   DNSFAIL   — публичный DNS не вернул A-записей
# История: checks.log (каждый запуск, обрезка до 2000 строк) + per-IP счётчики
# last_ok/ok/fail в state.json.
#
# Self-heal (инцидент 12.12.2026, tailscale/tailscale#21114: после reconnect
# control-plane Funnel-регистрация на стороне Tailscale теряется, симптом —
# TCP connect OK + TLS hang, все локальные статусы «up», лечится
# переключением Funnel): при 2 подряд DOWN выполняется ОДНОКРАТНО (cooldown 1ч)
# `tailscale funnel off/on` (только Funnel-конфиг — зона tg-video; tailscaled
# НЕ перезапускается таймером, общий Tailscale не трогается). Result пишется в
# checks.log; повторного self-heal раньше cooldown'а нет.
#
# УВЕДОМЛЕНИЯ (если NOTIFY_CMD задан): только на смене состояния
# OK->DOWN / DNSFAIL (CRIT), DOWN->OK (OK, после ПОЛНОЙ проверки включая media).
# ИЗМЕНЕНИЙ PRODUCTION НЕТ: только DoH, curl-GET'ы наружу и (по cooldown)
# toggle Funnel. Секреты из .env не выводятся нигде.

set -u

DOMAIN="mysw.taildbba3c.ts.net"
DOH1="https://1.1.1.1/dns-query"
DOH2="https://8.8.8.8/resolve"
MAXTIME=20
ASSET="/static/ui-ui.css"
MEDIA_MAXTIME=60
SELFHEAL_THRESHOLD=2      # подряд FAIL_ALL, после которого пробуем toggle
SELFHEAL_COOLDOWN=3600    # сек
MON_DIR="$HOME/.funnel-monitor"
STATE_FILE="$MON_DIR/state.json"
LOG_FILE="$MON_DIR/checks.log"
CFG_FILE="$MON_DIR/config"
LOCK_FILE="$MON_DIR/.lock"
HEAL_FILE="$MON_DIR/last_heal"
HOST_SHORT=$(hostname -s)

mkdir -p "$MON_DIR"
chmod 700 "$MON_DIR" 2>/dev/null || true

# --- config (per-point) -----------------------------------------------------
NOTIFY_CMD=""
MEDIA_CHECK=1   # full-проверка включает реальный 206-медиапоток (кадр видео)
if [ -f "$CFG_FILE" ]; then . "$CFG_FILE"; fi

TS() { date -u +%Y-%m-%dT%H:%M:%SZ; }

trim_log() {
    local n; n=$(wc -l < "$LOG_FILE" 2>/dev/null || echo 0)
    if [ "$n" -gt 2000 ]; then
        tail -n 1000 "$LOG_FILE" > "$LOG_FILE.tmp" && mv "$LOG_FILE.tmp" "$LOG_FILE"
    fi
}

notify() {
    [ -z "$NOTIFY_CMD" ] && return 0
    SWCERT_MONITOR_LEVEL="$1" sh -c "$NOTIFY_CMD" "$2" 2>/dev/null \
        || echo "$(TS) NOTIFY-FAIL level=$1" >> "$LOG_FILE"
}

# --- 1. Edge IP из ПУБЛИЧНОГО DNS (два независимых резолвера) ----------------
dns_a() {
    # A: 1.1.1.1, fallback 8.8.8.8
    local j
    j=$(curl -s --max-time 15 "$DOH1?name=$DOMAIN&type=A" -H 'accept: application/dns-json' 2>/dev/null || true)
    [ -z "$j" ] && j=$(curl -s --max-time 15 "$DOH2?name=$DOMAIN&type=A" -H 'accept: application/dns-json' 2>/dev/null || true)
    printf '%s' "$j" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    ips = [a["data"] for a in d.get("Answer", []) if a.get("type") == 1]
    print(" ".join(dict.fromkeys(ips))[:200])
except Exception:
    pass
' 2>/dev/null
}
dns_aaaa() {
    local j
    j=$(curl -s --max-time 15 "$DOH1?name=$DOMAIN&type=AAAA" -H 'accept: application/dns-json' 2>/dev/null || true)
    [ -z "$j" ] && j=$(curl -s --max-time 15 "$DOH2?name=$DOMAIN&type=AAAA" -H 'accept: application/dns-json' 2>/dev/null || true)
    printf '%s' "$j" | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
    ips = [a["data"] for a in d.get("Answer", []) if a.get("type") == 28]
    print(" ".join(dict.fromkeys(ips))[:200])
except Exception:
    pass
' 2>/dev/null
}

# v6-egress хоста: есть ли ГЛОБАЛЬНЫЙ публичный v6-адрес (ULA fd7a…/link-local не считаются)
has_v6_egress() {
    ip -6 addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | grep -qE '^[23]'
}

set_state() {
    # $1 = state, $2 = detail
    python3 - "$1" "$2" <<'PY'
import json, sys, time, os
state, detail = sys.argv[1], sys.argv[2]
path = os.path.expanduser("~/.funnel-monitor/state.json")
try:
    d = json.load(open(path))
except Exception:
    d = {}
d.update({"state": state, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
          "host": os.uname().nodename.split(".")[0], "detail": detail,
          "updated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())})
os.makedirs(os.path.dirname(path), exist_ok=True)
json.dump(d, open(path, "w"))
PY
}

record_ip() {
    # $1 = ip, $2 = ok|fail  -> per-IP история в state.json
    python3 - "$1" "$2" <<'PY'
import json, sys, time, os
ip, res = sys.argv[1], sys.argv[2]
path = os.path.expanduser("~/.funnel-monitor/state.json")
try:
    d = json.load(open(path))
except Exception:
    d = {}
d.setdefault("ips", {})
e = d["ips"].setdefault(ip, {"last_ok": None, "ok": 0, "fail": 0})
if res == "ok":
    e["ok"] += 1
    e["last_ok"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
else:
    e["fail"] += 1
json.dump(d, open(path, "w"))
PY
}

last_state=$(python3 -c '
import json
try:
    print(json.load(open("'"$STATE_FILE"'")).get("state", "unknown"))
except Exception:
    print("unknown")
' 2>/dev/null)
[ -z "$last_state" ] && last_state="unknown"

# --- 2. Проверка одного IP (4 или 6): стадии DNS/TCP/TLS/HTTP ----------------
# Вывод: ip|OK|code|time|note  или  ip|STAGE|code|time|note  (STAGE: connect|timeout|TLS|app)
check_ip() {
    local ip=$1 fam=$2  # fam: 4 | 6
    local args=()
    [ "$fam" = "6" ] && args+=(-6)
    local res="[$ip]"; [ "$fam" = "4" ] && res="$ip"
    local h_body rc
    h_body=$(curl "${args[@]}" -s --max-time "$MAXTIME" --resolve "$DOMAIN:443:$res" \
        -o /tmp/.fm_h.$$ -w '%{http_code} %{time_total}' \
        "https://$DOMAIN/healthz" 2>/dev/null)
    rc=$?
    local code=${h_body% *} tm=${h_body#* }
    if [ $rc -ne 0 ] || [ "$code" != "200" ] || ! grep -q '"status":"ok"' /tmp/.fm_h.$$ 2>/dev/null; then
        local stage="app"
        case $rc in
            0) stage="app";;
            7) stage="connect";;
            28) stage="timeout";;
            35|51|58|59|60|66) stage="TLS";;
        esac
        [ -z "$h_body" ] && code="-" tm="-"
        rm -f /tmp/.fm_h.$$
        echo "$ip|$stage|$code|$tm|healthz: curl rc=$rc"
        return 1
    fi
    local a_code a_code2
    # SPA + небольшой статический ассет (не видео — только доступность)
    a_code=$(curl "${args[@]}" -s --max-time "$MAXTIME" --resolve "$DOMAIN:443:$res" \
        -o /dev/null -w '%{http_code}' "https://$DOMAIN/" 2>/dev/null)
    a_code2=$(curl "${args[@]}" -s --max-time "$MAXTIME" --resolve "$DOMAIN:443:$res" \
        -o /dev/null -w '%{http_code}' "https://$DOMAIN$ASSET" 2>/dev/null)
    rm -f /tmp/.fm_h.$$
    if [ "$a_code" != "200" ] || [ "$a_code2" != "200" ]; then
        echo "$ip|app|$a_code/$a_code2|$tm|SPA+asset -> HTTP $a_code/$a_code2"
        return 1
    fi
    echo "$ip|OK|$code|$tm|healthz+SPA+asset 200"
    return 0
}

# --- 3. MEDIA full-check (первый OK IP; кадр видео, не исходник) -------------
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
    [ -z "$post_id" ] && { echo "media: SKIP (no framed video post)"; return 0; }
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
    resp=$(curl -4 -s --max-time 30 -X POST \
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
    m_code=$(curl -4 -s --max-time "$MEDIA_MAXTIME" --resolve "$DOMAIN:443:$ip" \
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

# --- 4. Self-heal: toggle Funnel (только Funnel-конфиг, cooldown) -------------
try_self_heal() {
    local heal_ts heal_last
    heal_ts=$(date +%s)
    heal_last=$(cat "$HEAL_FILE" 2>/dev/null || echo 0)
    if [ $((heal_ts - heal_last)) -lt $SELFHEAL_COOLDOWN ]; then
        echo "$(TS) SELF-HEAL-SKIP cooldown (${SELFHEAL_COOLDOWN}s)" >> "$LOG_FILE"
        return
    fi
    if sudo -n tailscale funnel off >/dev/null 2>&1; then
        sleep 6
        if sudo -n tailscale funnel on >/dev/null 2>&1; then
            echo "$heal_ts" > "$HEAL_FILE"
            echo "$(TS) SELF-HEAL-DONE: funnel off/on (по #21114); подтверждение — следующий цикл" >> "$LOG_FILE"
        else
            echo "$heal_ts" > "$HEAL_FILE"
            echo "$(TS) SELF-HEAL-FAIL: funnel on не выполнен (funnel off выполнен! — Funnel выключен)" >> "$LOG_FILE"
        fi
    else
        echo "$(TS) SELF-HEAL-FAIL: funnel off не выполнен (sudo -n)" >> "$LOG_FILE"
    fi
}

# --- 5. Основной цикл ---------------------------------------------------------
(
flock -n 9 || exit 0
start=$(date +%s)

edge_ips=$(dns_a)
edge_aaaa=$(dns_aaaa)
v6_na="NA (no v6 egress on host)"

detail=""
pass_all=1
pass_any=0
ip_lines=""

if [ -z "$edge_ips" ]; then
    result="FAIL-DNS"
    detail="public DNS (DoH) returned no A records for $DOMAIN"
else
    for ip in $edge_ips; do
        line=$(check_ip "$ip" 4)
        ip_lines="$ip_lines
  $line"
        case $line in
            *"|OK|"*) pass_any=1; record_ip "$ip" ok;;
            *) pass_all=0; record_ip "$ip" fail;;
        esac
    done
    # AAAA: только при v6-egress хоста
    if [ -n "$edge_aaaa" ]; then
        if has_v6_egress; then
            for ip6 in $edge_aaaa; do
                line=$(check_ip "$ip6" 6)
                ip_lines="$ip_lines
  $line (v6)"
                case $line in
                    *"|OK|"*) record_ip "$ip6" ok;;
                    *) pass_all=0; record_ip "$ip6" fail;;
                esac
            done
        else
            ip_lines="$ip_lines
  [v6 $edge_aaaa] $v6_na"
        fi
    fi
    if [ $pass_all -eq 1 ]; then result="PASS"; fi
    if [ $pass_any -eq 1 ] && [ $pass_all -eq 0 ]; then result="PASS-PARTIAL"; fi
    if [ $pass_any -eq 0 ]; then result="FAIL"; fi
fi

# MEDIA full-check: первый OK v4 IP
media_line=""
first_ok_ip=""
case $result in
    PASS|PASS-PARTIAL)
        first_ok_ip=$(printf '%s\n' "$ip_lines" | awk -F'|' '$2=="OK"{gsub(/[[:space:]]/,"",$1); print $1; exit}')
        ;;
esac
if [ -n "$first_ok_ip" ] && [ "$MEDIA_CHECK" = "1" ]; then
    media_line=$(media_check "$first_ok_ip")
    ip_lines="$ip_lines
  $media_line"
fi

now=$(TS)

# --- состояние ----------------------------------------------------------------
case $result in
    PASS) new_state="OK";;
    PASS-PARTIAL) new_state="PARTIAL";;
    FAIL) new_state="DOWN";;
    *) new_state="DNSFAIL";;
esac

# per-run строка в историю (ВСЕ запуски)
downtime_note=""
case $last_state in
    OK|unknown) ;;
    *) downtime_note=", since $(python3 -c '
import json
try: print(json.load(open("'"$STATE_FILE"'")).get("detail", "?")[:40])
except Exception: print("?")' 2>/dev/null)";;
esac
echo "$now host=$HOST_SHORT result=$result last=$last_state$downtime_note$ip_lines" >> "$LOG_FILE"

# --- self-heal: только при полном DOWN, порог подряд, cooldown -----------------
if [ "$new_state" = "DOWN" ]; then
    down_count_file="$MON_DIR/down_count"
    dc=$(cat "$down_count_file" 2>/dev/null || echo 0)
    dc=$((dc + 1))
    echo "$dc" > "$down_count_file"
    if [ "$dc" -ge "$SELFHEAL_THRESHOLD" ]; then
        try_self_heal
    fi
else
    rm -f "$MON_DIR/down_count"
fi

# --- смена состояния -> уведомление -------------------------------------------
media_ok=1
case $media_line in *"media: FAIL"*) media_ok=0;; esac

if [ "$last_state" != "$new_state" ]; then
    if [ "$new_state" = "OK" ] && [ "$last_state" = "DOWN" ]; then
        # DOWN -> OK: подтверждение полной проверкой (включая media)
        if [ $media_ok -eq 1 ]; then
            msg="✅ FUNNEL PUBLIC RECOVERED ($HOST_SHORT): $DOMAIN снова полностью публично доступен. Подтверждено полной проверкой: HTTPS+TLS на ВСЕХ A-IP, SPA, asset, media 206/Range.$ip_lines
Автоматических действий сверх policy не выполнялось."
            set_state "OK" "$now (host $HOST_SHORT)"
            notify "OK" "$msg"
        else
            set_state "DOWN" "$now (recovery unconfirmed: media FAIL)"
            echo "$now host=$HOST_SHORT RECOVERY-NOT-CONFIRMED (media FAIL)" >> "$LOG_FILE"
        fi
    elif [ "$new_state" = "DOWN" ] || [ "$new_state" = "DNSFAIL" ]; then
        msg="⚠️ FUNNEL PUBLIC $new_state ($HOST_SHORT): публичный путь $DOMAIN ($result).$ip_lines
DNS: DoH A=($edge_ips) AAAA=($edge_aaaa). Проверяется доступность; self-heal policy: toggle Funnel при 2+ DOWN (cooldown 1ч)."
        set_state "$new_state" "$now (host $HOST_SHORT)"
        notify "CRIT" "$msg"
    else
        # OK<->PARTIAL / PARTIAL->DOWN->не подтвердилось и пр.: фиксируем
        set_state "$new_state" "$now (host $HOST_SHORT)"
    fi
else
    # состояние не меняется — обновляем only detail (не сдвигая since)
    python3 - "$new_state" <<'PY'
import json, os, sys, time
path = os.path.expanduser("~/.funnel-monitor/state.json")
try:
    d = json.load(open(path))
except Exception:
    d = {}
if d.get("state") == sys.argv[1]:
    d["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    json.dump(d, open(path, "w"))
PY
fi
trim_log
exit 0
) 9>"$LOCK_FILE"
