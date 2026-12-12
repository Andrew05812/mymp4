# tools/

## tailnet_bridge.py — tailnet-only TCP-мост (запасной, сейчас НЕ активен)

`tools/tailnet_bridge.py` + unit `mymp4-tailnet-bridge.service` — stdlib TCP-релей
`0.0.0.0:8090 -> 127.0.0.1:8080` с source-фильтром (только 100.64.0.0/10,
fd7a::/48, loopback). Подъём и проверка: 12.12.2026 21:44–22:04 MSK
(P0-диагностика Mini App).

**Почему не используется (документировано, чтобы не переоткрывать):**
1. Привязка только к tailnet-IP (`100.116.158.118:8090`) на этом узле
   НЕ доставляется (таймауты local+remote) — только `0.0.0.0` bind работает.
2. С активным Funnel `tailscale serve <port>` недоступен:
   `listener already exists for port 443` (CLI 1.104.7, конфликт serve/funnel).
3. Кастомный порт через tailnet при активном netstack/serve: RST/timeout
   нестабильно (8091 раз отработал с ноутбука, 8090 — нет).
4. Основной fallback-план (Plan A) мост не использует: VPS nginx ->
   `https://100.116.158.118:443` (SNI mysw.taildbba3c.ts.net) -> Funnel-serve
   -> app. План A см. gmktec-infra, раздел P0-фолбэк.

Возможный ап-стрим для nginx на VPS, если потребуется HTTP-нога без TLS:
`ExecStart=/home/adelf/projects/tg-video/.venv/bin/python /home/adelf/projects/tg-video/tools/tailnet_bridge.py`
(unit уже в /etc/systemd/system/, disabled).
