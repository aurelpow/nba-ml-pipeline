"""Render a TTFLab card to a PNG image (1080x1350, exported at 2x)."""

import json
import logging
import pathlib

logger = logging.getLogger(__name__)

TEMPLATE_PATH = pathlib.Path(__file__).with_name("card_template.html")
CARD_WIDTH = 1080
CARD_HEIGHT = 1350

# Elements whose text is cut or runs out of its box
_OVERFLOW_JS = """
[...document.querySelectorAll('#card,.row,.nm,.more,.st')]
  .filter(e => e.scrollWidth > e.clientWidth + 1 || e.scrollHeight > e.clientHeight + (e.matches('.nm') ? 0 : 3))
  .map(e => (e.className || e.id) + ': ' + e.textContent.slice(0, 40))
"""


def card_html(content: dict) -> str:
    """The template with its content. "<" is escaped, so that a text cannot close
    the script tag that holds the JSON.
    """
    payload = json.dumps(content, ensure_ascii=False, allow_nan=False)
    template = TEMPLATE_PATH.read_text("utf-8")
    return template.replace("/*DATA*/", payload.replace("<", "\\u003c"), 1)


def render_card(content: dict, out: pathlib.Path) -> list[str]:
    """Render a card with Chromium.

    Args:
        content: Output of a builder of card_data.py.
        out: PNG file to write.

    Returns:
        The elements that do not fit, empty if the card is fine.
    """
    # Imported here: only the cards need Playwright and its browser
    from playwright.sync_api import sync_playwright

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            page = browser.new_page(
                viewport={"width": CARD_WIDTH, "height": CARD_HEIGHT},
                device_scale_factor=2,
            )
            page.set_content(card_html(content))
            page.wait_for_selector("body[data-ready]")
            overflow = page.evaluate(_OVERFLOW_JS)
            page.locator("#card").screenshot(path=str(out))
        finally:
            browser.close()
    if overflow:
        logger.warning("Card text does not fit: %s", overflow)
    return overflow
