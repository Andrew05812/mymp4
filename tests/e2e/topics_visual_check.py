"""Quick browser check of the 3.10.0 Topics tab (fixture app) + screenshots.

Run against a live fixture:  fixture_app.py --port 8200 --workdir .qa3100
Then:  .venv/Scripts/python.exe tests/e2e/topics_visual_check.py
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from playwright.async_api import async_playwright

BASE = "http://127.0.0.1:8200"
OUT = Path("qa-artifacts/3100-topics")
OUT.mkdir(parents=True, exist_ok=True)


async def main() -> None:
    async with async_playwright() as pw:
        br = await pw.chromium.launch(args=["--no-sandbox"])

        # 360 light: list (empty) -> create via UI -> preview
        ctx = await br.new_context(viewport={"width": 360, "height": 780},
                                   color_scheme="light", locale="ru-RU")
        page = await ctx.new_page()
        await page.goto(BASE + "/qa?theme=light", wait_until="domcontentloaded")
        await page.wait_for_timeout(700)
        await page.click("#tabnav button[data-tab='topics']")
        await page.wait_for_timeout(500)
        await page.screenshot(path=str(OUT / "01-topics-empty-360-light.png"))

        await page.click("[data-topics-new]")
        await page.wait_for_timeout(300)
        await page.fill('[data-tpf="name"]', "Кино-топик")
        await page.fill('[data-tpf="chat_id"]', "-100200")
        await page.fill('[data-tpf="topic_id"]', "5")
        await page.fill('[data-tpf="min_duration"]', "30")
        await page.screenshot(path=str(OUT / "02-topics-form-360-light.png"))
        await page.click("#topicForm button[type=submit]")
        await page.wait_for_timeout(800)
        await page.screenshot(path=str(OUT / "03-topics-created-360-light.png"))
        card = await page.locator(".tgv-topic").count()
        print("topic cards after create:", card)
        if card:
            await page.click("[data-topics-preview]")
            await page.wait_for_timeout(400)
            await page.click("[data-topics-runpreview]")
            await page.wait_for_timeout(600)
            await page.screenshot(path=str(OUT / "04-topics-preview-360-light.png"))
        await ctx.close()

        # dark 360 (topic persists in the shared workdir DB)
        ctx2 = await br.new_context(viewport={"width": 360, "height": 780},
                                    color_scheme="dark", locale="ru-RU")
        page2 = await ctx2.new_page()
        await page2.goto(BASE + "/qa?theme=dark", wait_until="domcontentloaded")
        await page2.wait_for_timeout(700)
        await page2.click("#tabnav button[data-tab='topics']")
        await page2.wait_for_timeout(500)
        await page2.screenshot(path=str(OUT / "05-topics-created-360-dark.png"))
        await ctx2.close()

        # 1024 light (desktop)
        ctx3 = await br.new_context(viewport={"width": 1024, "height": 768},
                                    color_scheme="light", locale="ru-RU")
        page3 = await ctx3.new_page()
        await page3.goto(BASE + "/qa?theme=light", wait_until="domcontentloaded")
        await page3.wait_for_timeout(700)
        await page3.click("#tabnav button[data-tab='topics']")
        await page3.wait_for_timeout(500)
        await page3.screenshot(path=str(OUT / "06-topics-1024-light.png"))
        await ctx3.close()

        await br.close()
    print("DONE")


if __name__ == "__main__":
    asyncio.run(main())
