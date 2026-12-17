import sys
import time
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
API_DIR = ROOT / "docs" / "api"


def wait_count(page, selector, minimum):
    for _ in range(40):
        if page.locator(selector).count() >= minimum:
            return
        time.sleep(0.5)


def click_open(page, block):
    if "open" not in (block.get_attribute("class") or ""):
        block.locator(".opblock-summary").first.click()
        page.wait_for_timeout(250)


def capture_agent(page, out):
    page.goto("http://localhost:8000/docs", wait_until="domcontentloaded", timeout=30000)
    wait_count(page, ".opblock", 2)

    for path in ("/api/agent/chat", "/api/agent/drafts"):
        block = page.locator(".opblock").filter(has_text=path).first
        click_open(page, block)

    models = page.locator(".models").first
    for name in ("ChatResponse", "AgentCard", "ToolCall", "ChatRequest"):
        title = models.locator(".model-title").filter(has_text=name)
        if title.count() == 0:
            title = models.get_by_text(name, exact=False).first
        if title.count():
            try:
                title.click(timeout=2000)
                page.wait_for_timeout(150)
            except Exception:
                pass

    page.screenshot(path=str(out), full_page=True)
    print("CAPTURED", out.name, out.stat().st_size)


def capture_service(page, out):
    page.goto("http://localhost:8080/swagger-ui/index.html", wait_until="domcontentloaded", timeout=30000)
    page.wait_for_selector("text=智能请假助手", timeout=30000)
    page.wait_for_timeout(2000)
    page.screenshot(path=str(out), full_page=True)
    print("CAPTURED", out.name, out.stat().st_size)


def main():
    API_DIR.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="msedge", headless=True)
        page = browser.new_page(viewport={"width": 1280, "height": 900}, device_scale_factor=1)
        capture_agent(page, API_DIR / "agent-docs-8000.png")
        capture_service(page, API_DIR / "swagger-8080.png")
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
