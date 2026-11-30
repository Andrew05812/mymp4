from playwright.sync_api import sync_playwright

BASE = "http://127.0.0.1:8091"

with sync_playwright() as pw:
    br = pw.chromium.launch(args=["--no-sandbox"])
    ctx = br.new_context(viewport={"width": 390, "height": 844})
    page = ctx.new_page()
    page.goto(BASE + "/qa", wait_until="domcontentloaded")
    page.wait_for_selector("#sourcesList .src", timeout=10000)
    out = page.evaluate("""() => {
      const res = [];
      document.querySelectorAll('button,[data-sel],select').forEach((el) => {
        const r = el.getBoundingClientRect();
        if (r.width > 0 && r.width < 30) {
          res.push({tag: el.tagName, cls: el.className, txt: (el.textContent||'').trim().slice(0,10),
                     parent: el.parentElement ? el.parentElement.className : '',
                     w: Math.round(r.width), h: Math.round(r.height)});
        }
      });
      return res.slice(0, 8);
    }""")
    for row in out:
        print(row)
    ctx.close()
    br.close()
