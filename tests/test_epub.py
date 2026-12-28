import json
import re
import zipfile
from io import BytesIO

import pytest

from epub_translator.epub import EpubError, add_terms, translate_epub
from epub_translator.translator import DemoTranslator, QuotaExhausted

PAGE = (
    '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en"><head><title>One</title></head><body>'
    '<p class="a">He said <em>very <b>loud</b></em> things&nbsp;&amp; left.<br/>Then <a href="#n">returned</a>.</p>'
    '<div>loose text<p>inner</p>tail text</div><pre>keep me</pre><img src="x.png" alt="a cat"/></body></html>'
)


class Upper(DemoTranslator):
    def translate(self, items, glossary, context):
        return {
            key: "".join(p if p.startswith(("<", "&")) else p.upper() for p in re.split(r"(<[^>]*>|&\w+;)", value))
            for key, value in items.items()
        }


class Names(DemoTranslator):
    cache_id = "names"

    def __init__(self):
        self.used = {}

    def extract_terms(self, text, known):
        return {"loud": "fuerte", "Zelda": "Zelda"}

    def translate(self, items, glossary, context):
        self.used |= glossary
        return items


class Fixed:
    cache_id = "fixed"
    batch_chars, batch_items, glossary_chars = 6000, 40, 30_000

    def __init__(self, reply: str):
        self.reply = reply

    def translate(self, items, glossary, context):
        return dict.fromkeys(items, self.reply)

    def extract_terms(self, text, known):
        return {}


@pytest.fixture
def book() -> bytes:
    out = BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("mimetype", "application/epub+zip")
        z.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="O/c.opf"/></rootfiles></container>')
        z.writestr("O/c.opf", '<package xmlns="http://www.idpf.org/2007/opf"><manifest><item href="c.xhtml" media-type="application/xhtml+xml"/></manifest></package>')
        z.writestr("O/c.xhtml", PAGE)
    return out.getvalue()


def page(data: bytes) -> str:
    with zipfile.ZipFile(BytesIO(data)) as z:
        assert z.infolist()[0].filename == "mimetype"
        return z.read("O/c.xhtml").decode()


def test_keeps_formatting(book):
    seen = []
    result = translate_epub(book, Upper(), "es", on_progress=seen.append)
    html = page(result.data)
    for want in [
        '<p class="a">HE SAID <em>VERY <b>LOUD</b></em>', '<a href="#n">RETURNED</a>.',
        "LOOSE TEXT<p>INNER</p>TAIL TEXT", "<pre>keep me</pre>", 'alt="A CAT"', 'xml:lang="es"',
    ]:
        assert want in html
    assert result.failed == 0
    assert seen[-1].done == result.total


@pytest.mark.parametrize("reply", ["<t1>unclosed & broken", "no placeholders"])
def test_bad_reply_never_damages_formatting(book, reply):
    result = translate_epub(book, Fixed(reply), "es")
    assert result.failed > 0
    assert "very <b>loud</b>" in page(result.data)


def test_rejects_non_epub():
    with pytest.raises(EpubError):
        translate_epub(b"not a zip", DemoTranslator(), "es")


def test_glossary_is_used_and_can_be_overridden(book, tmp_path):
    translator = Names()
    result = translate_epub(book, translator, "es", cache_dir=tmp_path, glossary={"loud": "ruidoso"})
    assert translator.used == {"loud": "ruidoso"}  # only terms present in the text
    assert result.glossary == {"loud": "ruidoso", "Zelda": "Zelda"}


class RunsOut(Names):
    cache_id = "quota"
    glossary_chars = 10

    def __init__(self, calls):
        super().__init__()
        self.calls = calls

    def extract_terms(self, text, known):
        if not self.calls:
            raise QuotaExhausted
        self.calls -= 1
        return {}


def test_glossary_resumes_after_quota_runs_out(book, tmp_path):
    with pytest.raises(QuotaExhausted):
        translate_epub(book, RunsOut(2), "es", cache_dir=tmp_path)
    second = RunsOut(100)
    translate_epub(book, second, "es", cache_dir=tmp_path)
    parts = json.loads(next(tmp_path.glob("*.glossary.json")).read_text())["parts"]
    assert 100 - second.calls == parts - 2


def test_notes_accumulate_without_renaming():
    known = {"李": "Li"}
    add_terms(known, {"李": {"translation": "Lee", "note": "female"}})
    add_terms(known, {"李": "Lee"})
    assert known == {"李": {"translation": "Li", "note": "female"}}


def test_later_batches_get_earlier_text_as_context(book):
    class OneAtATime(DemoTranslator):
        batch_items = 1

        def __init__(self):
            super().__init__()
            self.seen = []

        def translate(self, items, glossary, context):
            self.seen.append(context)
            return items

    translator = OneAtATime()
    translate_epub(book, translator, "es")
    assert translator.seen[0] == []
    assert translator.seen[1][0] == {"source": "One", "translation": "One"}
