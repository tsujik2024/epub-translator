import copy
import html.entities
import re
from dataclasses import dataclass
from typing import Callable
from xml.sax.saxutils import escape

from lxml import etree

from .translator import BadReply

INLINE = set(
    "a abbr acronym b bdi bdo big br cite code del dfn em font i img ins kbd mark q ruby rp rt "
    "s samp small span strike strong sub sup time tt u var wbr".split()
)
OPAQUE = set("script style pre code kbd samp svg math br img wbr".split())
XML_ENTITIES = {"amp", "lt", "gt", "quot", "apos"}


@dataclass
class Segment:
    source: str
    apply: Callable[[str], None]


def parse_xml(data: bytes) -> etree._ElementTree:
    # XML only knows five named entities, but many books use HTML ones such as &nbsp;
    def numeric(match: re.Match) -> bytes:
        name = match[1].decode()
        codepoint = html.entities.name2codepoint.get(name)
        if name in XML_ENTITIES or codepoint is None:
            return match[0]
        return f"&#{codepoint};".encode()

    data = re.sub(rb"&([A-Za-z][A-Za-z0-9]*);", numeric, data)
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    return etree.fromstring(data, parser).getroottree()


def local_name(el: etree._Element) -> str | None:
    # Comments and processing instructions have a non-string tag.
    return etree.QName(el).localname.lower() if isinstance(el.tag, str) else None


def is_protected(el: etree._Element) -> bool:
    name = local_name(el)
    return name is None or name in OPAQUE


def is_inline(el: etree._Element) -> bool:
    return is_protected(el) or (local_name(el) in INLINE and all(map(is_inline, el)))


def has_letters(text: str) -> bool:
    return any(char.isalpha() for char in re.sub(r"<[^>]*>|&\w+;", "", text))


def placeholder_ids(source: str) -> list[str]:
    return re.findall(r"<t(\d+)[ />]", source)


def parse_reply(reply: object, ids: list[str]) -> etree._Element:
    if not isinstance(reply, str):
        raise BadReply("Missing translation")
    try:
        root = etree.fromstring(f"<r>{reply}</r>", etree.XMLParser(resolve_entities=False))
    except etree.XMLSyntaxError as error:
        raise BadReply("Reply broke the markup") from error
    if sorted(str(el.tag) for el in root.iterdescendants()) != sorted(f"t{i}" for i in ids):
        raise BadReply("Placeholders do not match")
    return root


def encode(text: str | None, nodes: list[etree._Element]) -> tuple[str, dict]:
    # The model sees numbered placeholders, so it can move formatting but never rewrite attributes.
    table: dict[str, etree._Element] = {}

    def walk(el: etree._Element) -> str:
        key = str(len(table) + 1)
        table[key] = el
        if is_protected(el):
            return f"<t{key}/>"
        inner = escape(el.text or "") + "".join(walk(c) + escape(c.tail or "") for c in el)
        return f"<t{key}>{inner}</t{key}>"

    source = escape(text or "") + "".join(walk(n) + escape(n.tail or "") for n in nodes)
    return source, table


def rebuild(node: etree._Element, table: dict) -> etree._Element:
    original = table[node.tag[1:]]
    if is_protected(original):
        if node.text or len(node):
            raise BadReply("Text inside a protected element")
        new = copy.deepcopy(original)
    else:
        new = etree.Element(original.tag, attrib=dict(original.attrib), nsmap=original.nsmap)
        new.text = node.text
        new.extend([rebuild(child, table) for child in node])
    new.tail = node.tail
    return new


def run_segment(
    parent: etree._Element, before: etree._Element | None, nodes: list, source: str, table: dict
) -> Segment:
    def apply(translated: str) -> None:
        root = parse_reply(translated, list(table))
        # Build everything first so a bad reply leaves the page untouched.
        new_nodes = [rebuild(child, table) for child in root]
        start = 0 if before is None else parent.index(before) + 1
        for node in nodes:
            parent.remove(node)
        if before is None:
            parent.text = root.text
        else:
            before.tail = root.text
        parent[start:start] = new_nodes

    return Segment(source, apply)


def collect(el: etree._Element) -> list[Segment]:
    if is_protected(el):
        return []

    segments: list[Segment] = []
    before, nodes = None, []

    def flush() -> None:
        text = el.text if before is None else before.tail
        source, table = encode(text, nodes)
        if has_letters(source):
            segments.append(run_segment(el, before, nodes, source, table))

    for child in list(el):
        if is_inline(child):
            nodes.append(child)
        else:
            flush()
            segments += collect(child)
            before, nodes = child, []
    flush()
    return segments


def text_segment(el: etree._Element, attr: str | None = None) -> Segment | None:
    value = el.get(attr) if attr else el.text
    if not value or not has_letters(escape(value)):
        return None

    def apply(translated: str) -> None:
        text = parse_reply(translated, []).text or ""
        if attr:
            el.set(attr, text)
        else:
            el.text = text

    return Segment(escape(value), apply)
