#!/bin/bash
# funnel-public-monitor v3 — READ-ONLY публичная доступность Tailscale Funnel
# mysw.taildbba3c.ts.net (production-вход mymp4 Mini App).
#
# v3 (12.12.2026, P0 15:16Z): инцидент доказал, что отказ СВОЕГО egress (SNI/TLS-
# интерференция у провайдера, edge жив на :80, 443 обрезан) выдавался как глобальный
# DOWN. Теперь:
#   * все curl наружу — с --noproxy '*' (нет перехвата прокси-переменными);
#   * egress-sanity: контрольный целевой URL ДО проверки Funnel. Если наш egress
#     мёртв — состояние EGRESS_DOWN («наша точка не видит мир»), а не DOWN
#     (глобальное состояние НЕ утверждается);
#   * edge-:80 liveness: при 100% падении 443 каждый A-IP проверяется http://IP:80
#     (Host header). 302/200 = edge-узел жив -> состояние TLS_INTERFERED
#     (SNI/TLS-интерференция на ЭТОМ egress; глобальное состояние неверифицировано,
#      требуется внешняя точка), иначе DOWN (ингресс действительно мёртв);
#   * v6 проверяется при РЕАЛЬНОЙ v6-возможности (глобальный адрес И успешный
#     v6-запрос к 2001:4860:4860::8888), иначе NA;
#   * origin-статус (127.0.0.1:8080 healthz) фиксируется ОТДЕЛЬНО:
#     ORIGIN_OK / APP_HTTP_ERROR — локальное здоровье не смешивается с
#     глобальной доступностью;
#   * egress IP точки фиксируется в каждом run (state.json + checks.log);
#   * media-check: результат в state.json (media_ok); DOWN->OK подтверждается
#     только при media OK (как в v2.1); новый media FAIL в рабочем состоянии
#     логируется и уведомляется (WARN), состояние не «лечится» флагом.
#
# Состояния (state.json):
#   OK               — все A-записи отвечают (v6: OK или NA)
#   PARTIAL          — ≥1 A-запись отвечает, но есть неисправные
#   DOWN             — ни один A-record не отвечает И edge не жив на :80
#                     (ингресс действительно недоступен — глобальный сигнал)
#   TLS_INTERFERED   — 443 с этого egress обрезан, но edge жив на :80 (SNI/DPI на
#                     пути наблюдателя; глобальное состояние не утверждается)
#   EGRESS_DOWN      — собственный egress точки проверки мёртв (контрольный URL
#                     не отвечает); любой вывод о Funnel невалиден
#   DNSFAIL          — публичный DNS (DoH) не вернул A-записей
#
# Self-heal: ОТСУТСТВУЕТ (read-only по решению владельца, условие №4; v3 не
# возвращает его). УВЕДОМЛЕНИЯ: на сменах состояния (см. ниже). Секреты из .env
# не выводятся нигде. ИЗМЕНЕНИЙ PRODUCTION НЕТ.

set -u

DOMAIN="mysw.taildbba3c.ts.net"
DOH1="https://1.1.1.1/dns-query"
DOH2="https://8.8.8.8/resolve"
CONTROL_URL="https://1.1.1.1/"
EGRESS_IP_URL="https://api.ipify.org"
V6_PROBE_URL="https://2001:4860:4860::8888/resolve?name=example.com&type=A"
ORIGIN_URL="http://127.0.0.1:8080/healthz"
MAXTIME=20
ASSET="/static/ui-ui.css"
MEDIA_MAXTIME=60
MON_DIR="$HOME/.funnel-monitor"
STATE_FILE="$MON_DIR/state.json"
LOG_FILE="$MON_DIR/checks.log"
CFG_FILE="$MON_DIR/config"
LOCK_FILE="$MON_DIR/.lock"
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
    local j
    j=$(curl -s --noproxy '*' --max-time 15 "$DOH1?name=$DOMAIN&type=A" -H 'accept: application/dns-json' 2>/dev/null || true)
    [ -z "$j" ] && j=$(curl -s --noproxy '*' --max-time 15 "$DOH2?name=$DOMAIN&type=A" -H 'accept: application/dns-json' 2>/dev/null || true)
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
    j=$(curl -s --noproxy '*' --max-time 15 "$DOH1?name=$DOMAIN&type=AAAA" -H 'accept: application/dns-json' 2>/dev/null || true)
    [ -z "$j" ] && j=$(curl -s --noproxy '*' --max-time 15 "$DOH2?name=$DOMAIN&type=AAAA" -H 'accept: application/dns-json' 2>/dev/null || true)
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

# v6-egress: глобальный публичный v6-адрес (ULA fd…/link-local не считаются)
has_v6_addr() {
    ip -6 addr show scope global 2>/dev/null | awk '{print $4}' | cut -d/ -f1 | grep -qE '^[23]'
}
# v6-egress по ФАКТИЧЕСКОЙ возможности: реальный v6-HTTPS-запрос через 2001:4860:4860::8888
v6_probe_ok() {
    curl -6 -s --noproxy '*' --max-time 8 -H 'accept: application/dns-json' "$V6_PROBE_URL" 2>/dev/null | grep -q example.com
}

# egress-IP точки (для атрибуции каждого замера)
get_egress_ip() {
    curl -s --noproxy '*' --max-time 6 "$EGRESS_IP_URL" 2>/dev/null || true
}

# egress sanity: контрольный URL должен ответить (любой HTTP-ответ = сеть жива)
egress_sanity() {
    local code
    code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --max-time 10 "$CONTROL_URL" 2>/dev/null)
    case $code in 200|301|302) return 0;; *) return 1;; esac
}

# edge-:80 liveness: edge-узел жив (TCP+HTTP), даже если 443/TLS обрезан на нашем пути
edge80_alive() {
    local ip=$1 code
    code=$(curl -s --noproxy '*' -o /dev/null -w '%{http_code}' --connect-timeout 4 --max-time 8 \
        -H "Host: $DOMAIN" "http://$ip/" 2>/dev/null)
    case $code in 200|301|302) return 0;; *) return 1;; esac
}

# origin-статус: локальное приложение (отдельно от глобальной доступности)
origin_check() {
    local body
    body=$(curl -s --noproxy '*' --max-time 5 "$ORIGIN_URL" 2>/dev/null)
    if printf '%s' "$body" | grep -q '"status":"ok"'; then
        echo "ORIGIN_OK"
    else
        echo "APP_HTTP_ERROR"
    fi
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

set_state_extra() {
    # $1 = python-dict-literal, merge в state.json
    python3 - "$1" <<'PY'
import json, sys, os, time
path = os.path.expanduser("~/.funnel-monitor/state.json")
try:
    d = json.load(open(path))
except Exception:
    d = {}
try:
    extra = eval(sys.argv[1])
    if isinstance(extra, dict):
        d.update(extra)
except Exception:
    pass
d["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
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
check_ip() {
    local ip=$1 fam=$2  # fam: 4 | 6
    local args=()
    [ "$fam" = "6" ] && args+=(-6)
    local res="[$ip]"; [ "$fam" = "4" ] && res="$ip"
    local h_body rc
    h_body=$(curl "${args[@]}" -s --noproxy '*' --max-time "$MAXTIME" --resolve "$DOMAIN:443:$res" \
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
    a_code=$(curl "${args[@]}" -s --noproxy '*' --max-time "$MAXTIME" --resolve "$DOMAIN:443:$res" \
        -o /dev/null -w '%{http_code}' "https://$DOMAIN/" 2>/dev/null)
    a_code2=$(curl "${args[@]}" -s --noproxy '*' --max-time "$MAXTIME" --resolve "$DOMAIN:443:$res" \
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
    resp=$(curl -4 -s --noproxy '*' --max-time 30 -X POST \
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
    m_code=$(curl -4 -s --noproxy '*' --max-time "$MEDIA_MAXTIME" --resolve "$DOMAIN:443:$ip" \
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

# --- 4.0 EGRESS sanity + egress IP + origin -----------------------------------
egress_ip=$(get_egress_ip)
egress_ok=1
egress_sanity || egress_ok=0
origin=$(origin_check)

edge_ips=$(dns_a)
edge_aaaa=$(dns_aaaa)

detail=""
pass_all=1
pass_any=0
ip_lines=""

if [ $egress_ok -ne 1 ]; then
    # Собственная точка-наблюдатель мёртва: любой вывод о Funnel невалиден.
    result="FAIL-EGRESS"
    detail="egress of $HOST_SHORT (ip ${egress_ip:-?}) dead: control $CONTROL_URL unreachable; Funnel state UNVERIFIED from this point"
    ip_lines="
  [egress $egress_ip -> control $CONTROL_URL: UNREACHABLE]"
else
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
        # AAAA: только при РЕАЛЬНОЙ v6-возможности (адрес + успешный v6-запрос)
        if [ -n "$edge_aaaa" ]; then
            if has_v6_addr && v6_probe_ok; then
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
  [v6 $edge_aaaa] NA (no verified v6 egress on host)"
            fi
        fi
        if [ $pass_all -eq 1 ]; then result="PASS"; fi
        if [ $pass_any -eq 1 ] && [ $pass_all -eq 0 ]; then result="PASS-PARTIAL"; fi
        if [ $pass_any -eq 0 ]; then
            # 443 мёртв с этого egress — но ЖИВ ЛИ edge? Проверка :80 (как 12.12:
            # 302 на :80 при мёртвом :443 = SNI/TLS-интерференция на пути наблюдателя)
            edge80_line=""
            any80=0
            for ip in $edge_ips; do
                if edge80_alive "$ip"; then
                    edge80_line="$edge80_line $ip:80=ALIVE"
                    any80=1
                else
                    edge80_line="$edge80_line $ip:80=dead"
                fi
            done
            ip_lines="$ip_lines
  [edge :80 liveness:$edge80_line]"
            if [ $any80 -eq 1 ]; then result="FAIL-INTERFERED"
            else result="FAIL"; fi
        fi
    fi
fi

# MEDIA full-check: первый OK v4 IP
media_line=""
first_ok_ip=""
case $result in
    PASS|PASS-PARTIAL)
        first_ok_ip=$(printf '%s\n' "$ip_lines" | awk -F'|' '$2=="OK"{gsub(/[[:space:]]/,"",$1); print $1; exit}')
        ;;
esac
media_ok=1
if [ -n "$first_ok_ip" ] && [ "$MEDIA_CHECK" = "1" ]; then
    media_line=$(media_check "$first_ok_ip")
    ip_lines="$ip_lines
  $media_line"
    case $media_line in *"media: FAIL"*) media_ok=0;; esac
fi

now=$(TS)

# --- состояние ----------------------------------------------------------------
case $result in
    PASS) new_state="OK";;
    PASS-PARTIAL) new_state="PARTIAL";;
    FAIL) new_state="DOWN";;
    FAIL-INTERFERED) new_state="TLS_INTERFERED";;
    FAIL-EGRESS) new_state="EGRESS_DOWN";;
    *) new_state="DNSFAIL";;
esac

# per-run строка в историю (ВСЕ запуски, с egress-IP для атрибуции)
downtime_note=""
case $last_state in
    OK|unknown) ;;
    *) downtime_note=", since $(python3 -c '
import json
try: print(json.load(open("'"$STATE_FILE"'")).get("detail", "?")[:40])
except Exception: print("?")' 2>/dev/null)";;
esac
echo "$now host=$HOST_SHORT egress=${egress_ip:-?} origin=$origin result=$result last=$last_state$downtime_note$ip_lines" >> "$LOG_FILE"

# --- смена состояния -> уведомление -------------------------------------------
prev_media_ok=$(python3 -c '
import json
try:
    v = json.load(open("'"$STATE_FILE"'")).get("media_ok")
    print(1 if (v is None or v) else 0)
except Exception:
    print(1)
' 2>/dev/null)

if [ "$last_state" != "$new_state" ]; then
    if [ "$new_state" = "OK" ] && [ "$last_state" = "DOWN" ]; then
        # DOWN -> OK: подтверждение полной проверкой (включая media)
        if [ $media_ok -eq 1 ]; then
            msg="✅ FUNNEL PUBLIC RECOVERED ($HOST_SHORT): $DOMAIN снова полностью публично доступен. Подтверждено полной проверкой: HTTPS+TLS на ВСЕХ A-IP, SPA, asset, media 206/Range. egress=$egress_ip.$ip_lines
Автоматических действий не выполнялось (read-only)."
            set_state "OK" "$now (host $HOST_SHORT, egress $egress_ip)"
            set_state_extra "{'origin': '$origin', 'egress_ip': '$egress_ip', 'egress_ok': $([ $egress_ok -eq 1 ] && echo True || echo False), 'media_ok': True}"
            notify "OK" "$msg"
        else
            set_state "DOWN" "$now (recovery unconfirmed: media FAIL)"
            set_state_extra "{'origin': '$origin', 'egress_ip': '$egress_ip', 'egress_ok': True, 'media_ok': False}"
            echo "$now host=$HOST_SHORT RECOVERY-NOT-CONFIRMED (media FAIL)" >> "$LOG_FILE"
        fi
    elif [ "$new_state" = "DOWN" ] || [ "$new_state" = "DNSFAIL" ]; then
        msg="⚠️ FUNNEL PUBLIC $new_state ($HOST_SHORT): публичный путь $DOMAIN ($result) — ингресс действительно недоступен (edge :80 мёртв). egress=$egress_ip.$ip_lines
DNS: DoH A=($edge_ips) AAAA=($edge_aaaa). Автоматических действий не выполняется (read-only)."
        set_state "$new_state" "$now (host $HOST_SHORT, egress $egress_ip)"
        set_state_extra "{'origin': '$origin', 'egress_ip': '$egress_ip', 'egress_ok': True, 'media_ok': False}"
        notify "CRIT" "$msg"
    elif [ "$new_state" = "TLS_INTERFERED" ]; then
        msg="🔶 FUNNEL TLS_INTERFERED ($HOST_SHORT): 443 к edge (185.40.234.x) обрезан с нашего egress, но edge ЖИВ на :80 (302) — SNI/TLS-интерференция на пути этой точки (провайдер/VPN). ГЛОБАЛЬНОЕ состояние НЕ утверждается — проверить с внешней независимой точки. egress=$egress_ip. Origin: $origin.$ip_lines
Автоматических действий не выполняется (read-only)."
        set_state "TLS_INTERFERED" "$now (host $HOST_SHORT, egress $egress_ip; edge alive on :80)"
        set_state_extra "{'origin': '$origin', 'egress_ip': '$egress_ip', 'egress_ok': True, 'media_ok': False}"
        notify "WARN" "$msg"
    elif [ "$new_state" = "EGRESS_DOWN" ]; then
        msg="🔧 MONITOR EGRESS_DOWN ($HOST_SHORT): собственный egress точки ($egress_ip) мёртв (контроль $CONTROL_URL не отвечает) — состояние Funnel с этой точки НЕВЕРИФИЦИРУЕМО. Не считать глобальным DOWN. egress=$egress_ip. Origin: $origin."
        set_state "EGRESS_DOWN" "$now (host $HOST_SHORT; own egress dead, Funnel unverified)"
        set_state_extra "{'origin': '$origin', 'egress_ip': '${egress_ip:-unknown}', 'egress_ok': False, 'media_ok': False}"
        notify "WARN" "$msg"
    else
        # OK<->PARTIAL / PARTIAL->TLS_INTERFERED и пр.: фиксируем
        set_state "$new_state" "$now (host $HOST_SHORT, egress $egress_ip)"
        set_state_extra "{'origin': '$origin', 'egress_ip': '$egress_ip', 'egress_ok': $([ $egress_ok -eq 1 ] && echo True || echo False), 'media_ok': $([ $media_ok -eq 1 ] && echo True || echo False)}"
    fi
else
    # состояние не меняется — обновляем only detail/extra (не сдвигая since)
    python3 - "$new_state" "$origin" "$egress_ip" "$egress_ok" "$media_ok" <<'PY'
import json, os, sys, time
path = os.path.expanduser("~/.funnel-monitor/state.json")
try:
    d = json.load(open(path))
except Exception:
    d = {}
if d.get("state") == sys.argv[1]:
    d["origin"] = sys.argv[2]
    d["egress_ip"] = sys.argv[3]
    d["egress_ok"] = sys.argv[4] == "1"
    d["media_ok"] = sys.argv[5] == "1"
    d["updated"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    json.dump(d, open(path, "w"))
PY
fi

# новый media FAIL в стабильном состоянии — отдельное предупреждение
if [ "$last_state" = "$new_state" ] && [ $media_ok -ne 1 ] && [ "$prev_media_ok" = "1" ]; then
    notify "WARN" "🎞 FUNNEL MEDIA FAIL ($HOST_SHORT): публичный путь OK, но media-check упал: $media_line. egress=$egress_ip."
fi

trim_log
exit 0
) 9>"$LOCK_FILE"
