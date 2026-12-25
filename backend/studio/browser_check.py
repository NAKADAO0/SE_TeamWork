"""Trusted declarative browser test driver for run-local services."""

import json
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright


def main(request):
    targets = request["targets"]
    allowed = {urlsplit(url).netloc for url in targets.values()}
    assertions = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=request["browser"], headless=True)
        try:
            pages = {}

            def local_only(route):
                url = urlsplit(route.request.url)
                if url.scheme == "http" and url.netloc in allowed:
                    route.continue_()
                else:
                    route.abort()

            for step in request["steps"]:
                role = step.get("role", "default")
                if role not in pages:
                    page = browser.new_page(service_workers="block")
                    page.route("**/*", local_only)
                    pages[role] = page
                page = pages[role]
                page.set_default_timeout(min(30000, max(100, int(step.get("timeout", 6) * 1000))))
                op = step["op"]
                if op == "open":
                    path = step.get("path", "/")
                    if not path.startswith("/") or path.startswith("//"):
                        raise ValueError("Invalid relative URL")
                    page.goto(targets[step["target"]] + path)
                elif op == "fill":
                    page.locator(step["selector"]).fill(step["value"])
                elif op == "select":
                    page.locator(step["selector"]).select_option(label=step["value"])
                elif op == "click":
                    page.locator(step["selector"]).click()
                elif op == "expect":
                    text = step["text"].strip()
                    if not text:
                        raise ValueError("Empty assertion")
                    try:
                        page.locator(step["selector"]).get_by_text(text, exact=True).wait_for(
                            state="visible"
                        )
                    except Exception as exc:
                        raise ValueError(f"Missing visible text: {text}") from exc
                    assertions.append(text)
                else:
                    raise ValueError("Unregistered browser action")
            if not assertions:
                raise ValueError("No browser assertions")
            print(json.dumps(dict(assertions=assertions, roles=sorted(pages))))
        finally:
            browser.close()


if __name__ == "__main__":
    main(json.loads(Path(sys.argv[1]).read_text("utf8")))
