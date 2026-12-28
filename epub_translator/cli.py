import argparse
import json
import sys
from pathlib import Path

import uvicorn
from dotenv import find_dotenv, load_dotenv

from .ensemble import build_translator
from .epub import Progress, translate_epub
from .translator import LANGUAGES, PROVIDERS, DemoTranslator, QuotaExhausted


def show(progress: Progress) -> None:
    percent = 100 * progress.done // progress.total if progress.total else 100
    print(f"\r{progress.stage}: {percent}%   ", end="", flush=True)


def main() -> None:
    load_dotenv(find_dotenv(usecwd=True))
    parser = argparse.ArgumentParser(prog="epub-translator")
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve", help="open the web page")
    serve.add_argument("--port", type=int, default=3000)
    translate = commands.add_parser("translate", help="translate one book")
    translate.add_argument("book", type=Path)
    translate.add_argument("--to", required=True, choices=LANGUAGES)
    translate.add_argument("--provider", choices=PROVIDERS, default="gemini")
    translate.add_argument("--compare", action="store_true", help="edit from several drafts")
    translate.add_argument("--demo", action="store_true")
    translate.add_argument("--glossary", type=Path, help="JSON file of preferred translations")
    args = parser.parse_args()

    if args.command == "serve":
        print(f"Open http://localhost:{args.port}")
        uvicorn.run("epub_translator.server:app", port=args.port, log_level="warning")
        return

    translator = (
        DemoTranslator() if args.demo else build_translator(args.provider, args.to, args.compare)
    )
    preferred = json.loads(args.glossary.read_text("utf-8")) if args.glossary else None
    try:
        result = translate_epub(
            args.book.read_bytes(),
            translator,
            args.to,
            cache_dir=None if args.demo else Path(".cache"),
            on_progress=show,
            glossary=preferred,
        )
    except QuotaExhausted as error:
        sys.exit(f"\n{error}")
    output = args.book.with_name(f"{args.book.stem}.{args.to}.epub")
    output.write_bytes(result.data)
    print(f"\nSaved {output}")
    if result.glossary:
        glossary_file = output.with_suffix(".glossary.json")
        glossary_file.write_text(json.dumps(result.glossary, ensure_ascii=False, indent=2), "utf-8")
        print(f"Saved {glossary_file}")
    if result.failed:
        print(f"{result.failed} passages were left untranslated; run again to retry.")
