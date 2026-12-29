"""Real browser, temporary SQLite, two tenants, zero external feeds."""

import os
from pathlib import Path
from secrets import token_hex
from tempfile import TemporaryDirectory

from playwright.sync_api import expect, sync_playwright

from rolewatch.api import create_app
from rolewatch.settings import Settings

from .server import serve


def check(browser, url, one, two):
    path = Path(os.getenv("PREVIEW", "runs/preview.png"))
    path.parent.mkdir(parents=True, exist_ok=True)
    issues = []
    p = browser.new_page(viewport={"width": 1440, "height": 1000}, locale="zh-CN")
    p.on("pageerror", lambda e: issues.append(str(e)))
    p.on(
        "response",
        lambda r: issues.append(f"{r.status} {r.url}") if r.status >= 400 and r.status != 401 else None,
    )
    p.set_default_timeout(12000)
    p.goto(url)
    p.locator("#secret").fill(one)
    p.locator("#access button[type=submit]").click()
    p.locator("#sample").click()
    expect(p.locator(".change")).to_have_count(2)
    expect(p.locator(".record .pair")).to_have_count(3)
    expect(p.locator(".record")).to_contain_text("杭州 / 上海")
    assert p.evaluate("document.body.scrollWidth <= innerWidth")
    p.screenshot(path=path, full_page=True, animations="disabled")
    p.locator("#step").click()
    expect(p.locator("#feedback")).to_contain_text("暂时缺失")
    p.locator("#step").click()
    expect(p.locator(".record")).to_contain_text("下架")
    p.locator("#step").click()
    expect(p.locator(".record")).to_contain_text("重开")
    p.locator(".record [data-history]").click()
    expect(p.locator(".change")).to_have_count(3)
    expect(p.locator(".change").last).to_contain_text("初始")
    p.locator("[data-tab=log]").click()
    expect(p.locator("#stage tbody tr")).to_have_count(5)
    p.locator("[data-tab=inbox]").click()
    expect(p.locator("#unread")).to_have_text("4")
    p.locator("[data-read]").first.click()
    expect(p.locator("#unread")).to_have_text("3")
    p.set_viewport_size({"width": 390, "height": 844})
    p.locator("[data-tab=roles]").click()
    p.locator(".item").filter(has_text="Python").locator("[data-history]").click()
    expect(p.locator(".record")).to_contain_text("截止日期")
    assert p.evaluate("document.body.scrollWidth<=innerWidth")
    p.locator("#subscribe").click()
    p.locator("#newRule input[name=label]").fill("南京的实习")
    p.locator("#newRule input[name=city]").fill("南京")
    p.locator("#newRule button[type=submit]").click()
    expect(p.locator("#stage")).to_contain_text("南京的实习")
    p.locator(".item").filter(has_text="南京的实习").locator("[data-rule]").click()
    expect(p.locator("#stage")).to_contain_text("已暂停")
    p.locator("#login").click()
    p.locator("#secret").fill(two)
    p.locator("#access button[type=submit]").click()
    expect(p.locator("#welcome")).to_be_visible()
    expect(p.locator("body")).not_to_contain_text("南京的实习")
    assert not issues, issues
    p.close()
    print("OK dashboard: revision diff, closure/reopen, rules, inbox, two tenants, desktop + mobile")


def main():
    with TemporaryDirectory() as tmp, sync_playwright() as toolkit:
        one, two = token_hex(18), token_hex(18)
        with serve(create_app(Settings(Path(tmp), keys=f"a={one},b={two}"))) as url:
            browser = toolkit.chromium.launch(headless=True, channel=os.getenv("BROWSER_CHANNEL"))
            try:
                check(browser, url, one, two)
            finally:
                browser.close()


if __name__ == "__main__":
    main()
