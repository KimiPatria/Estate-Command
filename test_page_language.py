"""Page language (access_static/i18n.js): every page carries the settings menu,
loads the dictionary before the engine, and keeps chat content out of reach of
the translator. Static checks, no server. The browser check is
command_static/test/page_language.mjs."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).parent
PAGES = ["chat_static/chat.html", "forecast_static/outlook.html", "forecast_static/forecast.html",
         "forecast_static/model_health.html", "forecast_static/compare.html", "report_static/report.html",
         "access_static/users.html", "access_static/login.html", "experiment_static/forecast_lab.html"]


@pytest.mark.parametrize("page", PAGES)
def test_page_has_the_settings_menu_and_the_language_scripts(page):
    html = (ROOT / page).read_text(encoding="utf-8")
    assert "data-settings" in html, "the gear button opens theme + language"
    assert 'id="theme-btn"' not in html, "the old theme button is gone: the switch is in the settings menu"
    dict_at, engine_at = html.find("/access-static/i18n-id.js"), html.find("/access-static/i18n.js")
    assert 0 < dict_at < engine_at, "i18n-id.js (the dictionary) must load before i18n.js"
    assert engine_at < html.find("</head>"), "the engine loads in <head>, so the first paint is already translated"


def test_chat_content_is_never_translated():
    """Answers, the user's messages, result tables, chat titles and suggested
    follow-ups are in the language they were written in, not the page's."""
    js = (ROOT / "chat_static/chat.js").read_text(encoding="utf-8")
    for cls in ("user-pill", "answer", "slot-follow", "tbl-wrap", "sb-link", "chart-title", "rcard-name", "rpick-text"):
        assert re.search(r'class="' + cls + r'"[^>]*translate="no"', js), f".{cls} must carry translate=\"no\""
    html = (ROOT / "chat_static/chat.html").read_text(encoding="utf-8")
    assert re.search(r'id="chat-title"[^>]*translate="no"', html)


def test_dictionary_keys_are_unique_and_translated():
    src = (ROOT / "access_static/i18n-id.js").read_text(encoding="utf-8")
    body = src[src.index("strings: {"):src.index("patterns: [")]
    keys = re.findall(r"^\s*'((?:[^'\\]|\\.)*)'\s*:", body, flags=re.M)
    keys += re.findall(r'^\s*"((?:[^"\\]|\\.)*)"\s*:', body, flags=re.M)
    assert len(keys) > 300
    dupes = {k for k in keys if keys.count(k) > 1}
    assert not dupes, f"duplicate keys (the later one silently wins): {sorted(dupes)}"


def test_page_language_is_sent_only_as_the_tie_breaker():
    """The chat request carries the page language as `page_lang`; the server
    uses it only for a first message with no language of its own
    (chat_language.decide, tested in test_chat_language.py)."""
    js = (ROOT / "chat_static/chat.js").read_text(encoding="utf-8")
    body = js[js.index("JSON.stringify({\n        message: text"):]
    body = body[:body.index("}),")]
    assert "page_lang: window.I18N ? I18N.lang : 'en'" in body
