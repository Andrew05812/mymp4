# Curated evidence — 3.5.1

Подвыборка ключевых артефактов QA-прогонов (полные прогоны лежат локально в соседних
каталогах и в `.gitignore`). Скриншоты — из изолированного QA-стека (fixture-данные,
не production).

## session-7-user — глубокий пользовательский E2E (25/25 шагов)

| Файл | Что доказывает |
|---|---|
| `session-7-user/01-open.png` | Приложение открылось, источники и фильтры отрисованы |
| `session-7-user/07-cat-created.png` | Категория создана и видна в списке |
| `session-7-user/10-archive-confirm.png` | Confirm-диалог архивации |
| `session-7-user/11-archive-roundtrip.png` | Archive→restore вернул исходный источник в активный список (D8) |
| `session-7-user/23-queue-resend.png` | Действие «Отправить ещё раз» в очереди |
| `session-7-user/29-rules-saved.png` | Глобальные правила сохранены и видны в форме (D7) |
| `session-7-user/31-after-reload.png` | Состояние переживает перезагрузку страницы |
| `session-7-user/32-dark.png` | Тёмная тема |
| `session-7-user/session.json` | Машинный итог: finished, network/console счётчики |

## session-8-edge — краевые сценарии (16/16 шагов, финальный прогон)

| Файл | Что доказывает |
|---|---|
| `session-8-edge/02-long-unicode.png` | 100-символьное unicode/emoji-имя категории создано (D11/D13) |
| `session-8-edge/03-rapid-tabs.png` | Быстрое переключение вкладок стабильно |
| `session-8-edge/05-rules-ws.png` | Правила: whitespace-ключевые слова и восстановление значений |
| `session-8-edge/session.json` | Итог прогона |

## diag-7 — до/после фикса D7 (глобальные правила)

| Файл | Что доказывает |
|---|---|
| `diag-7/d2-after-save.png` | До фикса: после сохранения поля ключевых слов пустые |
| `diag-7/d2-after-refresh.png` | До фикса: после перезагрузки значения не вернулись |
| `diag-7/d1-end.png` | Итог диагностической сессии |

## Отчёты свитов

- `ux-report.json` — UX-свит: 49/49 (матрица 320–768px, диалоги, ошибки сети).
- `visual-report.json` — визуальный свит: 219/219 (89 скриншотов, 8 viewport × light/dark + потоки).
- `ux-queue.png` — очередь на 390px после CSS-фикса D4 (стат-строка не обрезается).
- `ux-320-sources.png` — список источников на 320px (D3: bulk-кнопки на одной строке).
- `visual-390-sources.png` — визуальный эталон источников (390×844, light).
