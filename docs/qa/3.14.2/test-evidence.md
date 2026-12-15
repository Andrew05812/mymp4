# 3.14.2 — тестовые доказательства (сводка прогонов)

Правило: один зелёный прогон ≠ стабильность. Каждый обязательный прогон
имеет команду, результат и артефакт. Non-zero exit на любой обязательный
провал — соблюдается (browser E2E и workflow E2E возвращают RC).

## Локальные прогенты (Windows, `.venv`)

| Набор | Команда | Результат |
|---|---|---|
| Полный pytest | `.venv/Scripts/python.exe -m pytest -q -p no:warnings` | **628 passed, 2 skipped** (310s) — было 591 в 3.14.1, +37 новых: 23 entities UTF-16, 11 chunk-семантика, 3 stages |
| Frontend node | `node --test tests/frontend/ tests/ui-ops.test.mjs tests/ui-posts.test.mjs` | **48/48 pass, 0 fail** |
| Браузерный E2E прогон 1 | `tests/e2e/e2e_3141_reliability.py --port 8099 --only D,E,F,G` (отладка фаз) — затем полный | **41/41, RC=0**, phase_errors=[] — `qa-artifacts/3142/browser_e2e_verdict.json` |
| Браузерный E2E прогон 2 (стабильность) | полный A–J | **41/41, ok=true**, phase_errors=[] — `qa-artifacts/3142/browser_e2e_verdict_run2.json` (2/2 зелёных прогона) |
| Парольный набор §6 | `pytest tests/test_password_auth.py tests/test_auth_mgmt_3140.py tests/test_auth_api_3140.py` | **42/42** с активным Argon2id |
| Стриминговый набор | `pytest tests/test_media_stream_3120.py tests/test_stream_reliability_3140.py tests/test_media_stream_20261211.py tests/test_stages_3142.py` | **55 + 3 = 58 зелёных** |

## Linux (Docker, `mp4linux-base:latest`)

```
MSYS_NO_PATHCONV=1 docker run --rm -v ".../mymp4:/app" mp4linux-base:latest bash -c
  "cd /app && pip install -q pytest httpx anyio argon2-cffi; pytest -q -p no:warnings; exit ${PIPESTATUS[0]}"
```

Результат: **EXIT=0** (полный набор; авторитетный показатель — summary-
строка в Linux-образе не печатается по соглашению 3.14.x).

## Прод (read-only, до деплоя)

- TTFB-зонд: `qa-artifacts/3142/ttfb_prod_predeploy.json` — RC=0, 8/8
  probe со статусами 206 (анализ — production-ttfb-analysis.md);
- workflow E2E и смоук — на этапе §10 (после деплоя).

## Интерпретация

- 628/2: два skip — существующие условные пропуски (не связаны с 3.14.2);
- timing-flaky `test_tasks_run_in_parallel_via_gather` в полном прогоне
  3.14.2 НЕ падал (Windows и Linux);
- вердикт браузерного E2E хранится в gitignored `qa-artifacts/` (полные
  значения тикетов нигде не фиксируются; в verdict — только 8-hex префиксы).