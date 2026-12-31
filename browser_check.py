"""Run against a temporary in-memory desk with Playwright and Google Chrome."""
import subprocess
import sys

from playwright.sync_api import sync_playwright


def exercise(page, url):
    page.goto(url)
    page.wait_for_selector(".ticket")
    assert page.locator(".ticket").count() == 5
    page.fill("#note", "Verify the queue")
    page.locator(".ticket").nth(1).click()
    page.locator(".ticket").first.click()
    assert page.input_value("#note") == "Verify the queue"
    page.click(".primary")
    page.wait_for_selector(".note")
    page.fill("#note", "Printed a test label")
    page.click(".primary")
    page.wait_for_selector("text=Reopen case")
    with page.expect_download() as download:
        page.click("#export")
    report = download.value.path().read_text(encoding="utf-8")
    assert "#106" not in report and "#112" in report
    page.select_option("#filter", "Resolved")
    assert page.locator(".ticket").count() == 1
    page.fill("#note", "Follow up")
    page.click(".primary")
    page.wait_for_selector("text=No cases match these filters.")
    page.set_viewport_size({"width": 380, "height": 850})
    page.select_option("#filter", "All cases")
    assert page.evaluate("document.documentElement.scrollWidth") <= 380
    assert "5 open" in page.locator("#count").inner_text()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome")
        proc = subprocess.Popen([sys.executable, "desk.py", "--db", ":memory:", "--port", "0"],
                                stdout=subprocess.PIPE, text=True)
        try:
            exercise(browser.new_page(), proc.stdout.readline().strip().split()[-1])
        finally:
            proc.terminate()
            proc.wait(timeout=5)
            browser.close()
