import hashlib
import html
import json
import logging
import posixpath
import re
import threading
import zipfile
from collections import Counter
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Callable, Iterator
from urllib.parse import unquote

from lxml import etree

from .markup import Segment, collect, parse_reply, parse_xml, placeholder_ids, text_segment
from .translator import BadReply, Glossary, Translator

CONTEXT_PASSAGES = 6
CONTEXT_CHARS = 1500
MAX_UNPACKED = 300 * 1024 * 1024
DC = "{http://purl.org/dc/elements/1.1/}"
XML_LANG = "{http://www.w3.org/XML/1998/namespace}lang"


class EpubError(Exception):
    pass


class Cancelled(Exception):
    pass


@dataclass
class Progress:
    done: int
    total: int
    file: str = ""
    sample: tuple[str, str] | None = None
    stage: str = "translating"


@dataclass
class Result:
    data: bytes
    total: int
    failed: int
    glossary: Glossary


def read_archive(data: bytes) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED:
                raise EpubError("This EPUB is too large when unpacked.")
            return {i.filename: archive.read(i) for i in archive.infolist() if not i.is_dir()}
    except zipfile.BadZipFile as error:
        raise EpubError("This file is not an EPUB.") from error


def load_xml(files: dict[str, bytes], name: str) -> etree._ElementTree:
    if name not in files:
        raise EpubError(f"Not a valid EPUB: missing {name}")
    try:
        return parse_xml(files[name])
    except etree.XMLSyntaxError as error:
        raise EpubError(f"Invalid XML in {name}: {error}") from error


def check_drm(files: dict[str, bytes]) -> None:
    name = "META-INF/encryption.xml"
    if name not in files:
        return
    for method in load_xml(files, name).iterfind(".//{*}EncryptionMethod"):
        # Font obfuscation is listed here too, but leaves the text readable.
        if not re.search(r"obfuscation|pdf/enc#RC", method.get("Algorithm", "")):
            raise EpubError("This EPUB is DRM-protected and can't be translated.")


def page_segments(tree: etree._ElementTree, lang: str) -> Iterator[Segment | None]:
    root = tree.getroot()
    yield from map(text_segment, root.iter("{*}title"))
    for body in root.iter("{*}body"):
        yield from collect(body)
        for el in body.iter("{*}*"):
            yield text_segment(el, "alt")
            yield text_segment(el, "title")
    for attr in ("lang", XML_LANG):
        if attr in root.attrib:
            root.set(attr, lang)


def find_segments(files: dict[str, bytes], lang: str) -> tuple[dict, list[tuple[str, Segment]]]:
    container = load_xml(files, "META-INF/container.xml")
    rootfile = container.find(".//{*}rootfile")
    if rootfile is None:
        raise EpubError("Not a valid EPUB: no package file listed")
    opf_path = rootfile.get("full-path", "")
    opf = load_xml(files, opf_path)
    trees = {opf_path: opf}
    found: list[tuple[str, Segment]] = []

    for item in opf.iterfind(".//{*}manifest/{*}item"):
        kind = item.get("media-type")
        if kind not in ("application/xhtml+xml", "application/x-dtbncx+xml"):
            continue
        href = unquote(item.get("href", ""))
        path = posixpath.normpath(posixpath.join(posixpath.dirname(opf_path), href))
        trees[path] = tree = load_xml(files, path)
        segments = (
            map(text_segment, tree.getroot().iter("{*}text"))
            if kind == "application/x-dtbncx+xml"
            else page_segments(tree, lang)
        )
        found += [(path, s) for s in segments if s]

    found += [(opf_path, s) for el in opf.iterfind(f".//{DC}title") if (s := text_segment(el))]
    for el in opf.iterfind(f".//{DC}language"):
        el.text = lang
    return trees, found


def make_batches(sources: list[str], max_chars: int, max_items: int) -> list[list[str]]:
    batches: list[list[str]] = []
    size = 0
    for source in sources:
        if not batches or size + len(source) > max_chars or len(batches[-1]) >= max_items:
            batches.append([])
            size = 0
        batches[-1].append(source)
        size += len(source)
    return batches


def plain(text: str) -> str:
    return html.unescape(re.sub(r"<[^>]*>", "", text))


def as_entry(value: str | dict[str, str]) -> dict[str, str]:
    return {"translation": value} if isinstance(value, str) else value


def add_terms(known: Glossary, found: Glossary) -> None:
    for term, value in found.items():
        if term not in known:
            known[term] = value
            continue
        # The first rendering wins so nobody gets renamed, but notes improve as the book goes on.
        old, new = as_entry(known[term]), as_entry(value)
        if new.get("note"):
            known[term] = {**old, "note": new["note"]}


def preceding(
    sources: list[str], start: int, cache: dict[str, str]
) -> list[dict[str, str]]:
    context: list[dict[str, str]] = []
    size = 0
    for source in reversed(sources[max(0, start - CONTEXT_PASSAGES) : start]):
        entry = {"source": plain(source)}
        if source in cache:
            entry["translation"] = plain(cache[source])
        size += len(entry["source"])
        if size > CONTEXT_CHARS:
            break
        context.insert(0, entry)
    return context


def build_glossary(
    sources: list[str],
    translator: Translator,
    path: Path | None,
    on_progress: Callable[[Progress], None],
    cancel: threading.Event | None,
) -> Glossary:
    chunks = make_batches([plain(s) for s in sources], translator.glossary_chars, len(sources))
    # Saved after every part, because a daily quota can run out halfway through a long book.
    state = load_json(path) or {"parts": 0, "terms": {}}
    for number in range(state["parts"], len(chunks)):
        if cancel and cancel.is_set():
            raise Cancelled
        on_progress(Progress(number, len(chunks), stage="glossary"))
        for attempt in range(3):
            try:
                found = translator.extract_terms("\n".join(chunks[number]), state["terms"])
            except BadReply as error:
                logging.warning("Glossary part %d, attempt %d: %s", number + 1, attempt + 1, error)
                continue
            add_terms(state["terms"], found)
            break
        state["parts"] = number + 1
        save_json(path, state)
    return state["terms"]


def pack(files: dict[str, bytes]) -> bytes:
    out = BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        # The EPUB spec requires "mimetype" to be the first entry, uncompressed.
        archive.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
        for name, data in files.items():
            if name != "mimetype":
                archive.writestr(name, data)
    return out.getvalue()


def load_json(path: Path | None) -> dict | None:
    if not path or not path.exists():
        return None
    return json.loads(path.read_text("utf-8"))


def save_json(path: Path | None, value: dict) -> None:
    if not path:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False), "utf-8")
    tmp.replace(path)


def translate_epub(
    data: bytes,
    translator: Translator,
    lang: str,
    cache_dir: Path | None = None,
    on_progress: Callable[[Progress], None] = lambda _: None,
    cancel: threading.Event | None = None,
    glossary: Glossary | None = None,
) -> Result:
    files = read_archive(data)
    check_drm(files)
    trees, found = find_segments(files, lang)

    counts = Counter(segment.source for _, segment in found)
    ordered = list(counts)
    position = {source: i for i, source in enumerate(ordered)}
    file_of = {segment.source: path for path, segment in found}

    # Keyed by book, model and language so a stopped run resumes without paying twice.
    book_key = hashlib.sha256(f"{translator.cache_id}:notes".encode() + data).hexdigest()
    glossary_path = cache_dir / f"{book_key}.glossary.json" if cache_dir else None
    terms = build_glossary(list(counts), translator, glossary_path, on_progress, cancel)
    for term, value in (glossary or {}).items():
        entry = {**as_entry(terms.get(term, {})), **as_entry(value)}
        terms[term] = entry if entry.get("note") else entry["translation"]

    # Editing the glossary changes the key, so old wording isn't reused.
    digest = hashlib.sha256((book_key + json.dumps(terms, sort_keys=True)).encode()).hexdigest()
    cache_path = cache_dir / f"{digest}.json" if cache_dir else None
    cache: dict[str, str] = load_json(cache_path) or {}
    total = len(found)
    done = sum(n for source, n in counts.items() if source in cache)

    def run(batch: list[str], attempt: int = 1) -> None:
        nonlocal done
        if cancel and cancel.is_set():
            raise Cancelled

        bad, sample = [], None
        try:
            context = preceding(ordered, position[batch[0]], cache)
            nearby = [*(entry["source"] for entry in context), *map(plain, batch)]
            text_in_batch = " ".join(nearby).casefold()
            relevant = {k: v for k, v in terms.items() if k.casefold() in text_in_batch}
            items = {str(i): s for i, s in enumerate(batch)}
            reply = translator.translate(items, relevant, context)
        except BadReply:
            reply = {}
        for i, source in enumerate(batch):
            try:
                text = reply.get(str(i))
                parse_reply(text, placeholder_ids(source))
            except BadReply:
                bad.append(source)
                continue
            cache[source] = text
            done += counts[source]
            sample = sample or (plain(source)[:200], plain(text)[:200])

        save_json(cache_path, cache)
        on_progress(Progress(done, total, file_of[batch[0]], sample))

        if len(bad) > 1:
            mid = len(bad) // 2
            run(bad[:mid])
            run(bad[mid:])
        elif bad and attempt < 3:
            run(bad, attempt + 1)

    on_progress(Progress(done, total))
    for batch in make_batches(
        [s for s in counts if s not in cache], translator.batch_chars, translator.batch_items
    ):
        run(batch)

    failed = 0
    for _, segment in found:
        if segment.source not in cache:
            failed += 1
            continue
        try:
            segment.apply(cache[segment.source])
        except BadReply:
            failed += 1

    for path, tree in trees.items():
        files[path] = etree.tostring(tree, encoding="utf-8", xml_declaration=True)
    return Result(pack(files), total, failed, terms)
