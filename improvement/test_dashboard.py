"""Optional UI contract test. Requires Playwright and Chrome. Uses a disposable DB and Flask client."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from simulator import engine, web, history


class Dashboard(unittest.TestCase):
    def test_render_and_controls(self):
        from playwright.sync_api import expect, sync_playwright

        with tempfile.TemporaryDirectory() as temp, sync_playwright() as p:
            store = history.History(Path(temp) / "lab.sqlite")
            cfg = dict(scope="full", profile="all", seed=42, mode="fusion")
            key = store.create(cfg)
            engine.simulate(store, key, cfg, engine.Control())
            evidence = store.read(key)
            self.assertEqual(evidence["state"], "completed")
            client = web.create_app(store, 8765).test_client()
            base = "http://127.0.0.1:8765"
            offline = False

            def reply(route):
                r = route.request
                if not r.url.startswith(base + "/") or offline:
                    route.abort()
                    return
                headers = {
                    k: v for k, v in r.headers.items() if k in ("origin", "content-type", "x-lab")
                }
                q = client.open(
                    r.url[len(base) :],
                    base_url=base,
                    method=r.method,
                    data=r.post_data,
                    headers=headers,
                )
                route.fulfill(
                    status=q.status_code,
                    body=q.data,
                    headers={
                        "content-type": q.content_type,
                        "content-security-policy": q.headers["Content-Security-Policy"],
                    },
                )
                q.close()

            browser = p.chromium.launch(
                channel="chrome", headless=True, args=["--disable-background-networking"]
            )
            try:
                page = browser.new_page(viewport={"width": 1440, "height": 950})
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.set_default_timeout(12000)
                page.route("**/*", reply)
                page.goto(base)
                page.wait_for_selector(".matrix")
                pairs = evidence["pairs"]
                self.assertEqual(page.locator("button.cell").count(), len(pairs))
                visible = page.locator("button.cell").evaluate_all(
                    "(cells)=>Object.fromEntries(cells.map(c=>[c.dataset.case,c.classList[1]]))"
                )
                self.assertEqual(visible, {r["id"]: r["candidate"]["grade"]["state"] for r in pairs})
                for i, s in enumerate(("pass", "fail"), 1):
                    self.assertEqual(
                        int(page.locator(".figure").nth(i).inner_text()),
                        list(visible.values()).count(s),
                    )
                for r in pairs:
                    if r["candidate"]["grade"]["state"] != "fail":
                        continue
                    page.locator('button.cell[data-case="' + r["id"] + '"]').click()
                    page.wait_for_selector("dialog table")
                    self.assertEqual(
                        page.locator("dialog tr.bad").count(), len(r["candidate"]["grade"]["errors"])
                    )
                    page.keyboard.press("Escape")
                page.click("nav [data-page=tests]")
                page.select_option("[data-field=state]", "fail")
                self.assertEqual(
                    page.locator("#results tbody tr").count(), list(visible.values()).count("fail")
                )
                page.click("nav [data-page=compare]")
                self.assertEqual(page.locator("main tbody tr").count(), 11)
                page.click("nav [data-page=companies]")
                page.click("[data-company=A]")
                page.wait_for_selector("dialog table")
                company = next(c for c in evidence["manifest"]["companies"] if c["code"] == "A")
                self.assertEqual(page.locator("dialog tbody tr").count(), company["postings"])
                page.keyboard.press("Escape")
                page.click("nav [data-page=shield]")
                self.assertIn(evidence["head"], page.locator("main").inner_text())
                page.click("nav [data-page=home]")
                page.set_viewport_size({"width": 390, "height": 844})
                self.assertLessEqual(page.evaluate("document.body.scrollWidth"), 390)
                page.click("[data-action=language]")
                self.assertEqual(page.locator("h1").first.inner_text(), "评估总览")
                page.click("[data-action=language]")
                offline = True
                page.evaluate("refresh(true)")
                self.assertTrue(page.locator("#alert").is_visible())
                self.assertEqual(page.locator(".figure").count(), 0)
                offline = False
                page.evaluate("refresh(true)")
                page.click("[data-action=new]")
                page.select_option("[name=scope]", "smoke")
                page.click("form .primary")
                page.click("[data-action=pause]")
                page.click("[data-action=resume]")
                expect(page.locator("button.cell.pass")).to_have_count(11, timeout=45000)
                page.click("[data-action=replay]")
                page.click("[data-action=cancel]")
                expect(page.locator("main")).to_contain_text("Cancelled", timeout=45000)
                self.assertEqual(store.index()[0]["state"], "cancelled")
                self.assertEqual(len(store.index()), 3)
                self.assertEqual(store.read(key)["head"], evidence["head"])
                self.assertEqual(errors, [])
            finally:
                browser.close()


if __name__ == "__main__":
    unittest.main()
