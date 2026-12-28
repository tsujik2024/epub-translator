import httpx
import pytest

from epub_translator import ensemble


class Editor:
    cache_id = "editor"
    batch_chars, batch_items, glossary_chars = 6000, 40, 30_000

    def _ask(self, prompt, payload):
        self.payload = payload
        return payload["passages"]


def fake_post(url, **request):
    if "googleapis" in url:
        body = {"data": {"translations": [{"translatedText": "g &#39;" + q} for q in request["json"]["q"]]}}
    else:
        body = [{"translations": [{"text": "m " + item["Text"]}]} for item in request["json"]]
    fake_post.calls += 1
    return httpx.Response(200, json=body)


def test_editor_gets_original_glossary_and_drafts(monkeypatch):
    monkeypatch.setenv("GOOGLE_TRANSLATE_API_KEY", "g")
    monkeypatch.setenv("MICROSOFT_TRANSLATOR_KEY", "m")
    monkeypatch.setattr(httpx, "post", fake_post)
    fake_post.calls = 0
    editor = Editor()
    translator = ensemble.EnsembleTranslator(editor, "en")

    items = {"0": "<t1>你好</t1>"}
    for _ in range(2):
        assert translator.translate(items, {"你": "you"}, []) == items

    assert editor.payload["drafts"] == {"google": {"0": "g '你好"}, "microsoft": {"0": "m 你好"}}
    assert editor.payload["passages"] == items
    assert translator.cache_id == "editor+google+microsoft"
    assert fake_post.calls == 2


def test_needs_at_least_one_service(monkeypatch):
    monkeypatch.delenv("GOOGLE_TRANSLATE_API_KEY", raising=False)
    monkeypatch.delenv("MICROSOFT_TRANSLATOR_KEY", raising=False)
    with pytest.raises(RuntimeError):
        ensemble.EnsembleTranslator(Editor(), "en")
