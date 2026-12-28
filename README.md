# EPUB Translator

Translate EPUB books with Gemini or Claude while keeping their formatting, and watch the progress live.
Written in Python, with a small TypeScript web page.

> [!IMPORTANT]
> Hi! Please only use this on books you actually have the rights to translate. That means stuff you
> wrote, public domain books, or books where you got permission. Just owning a copy doesn't
> necessarily count. And please don't share or sell translations without permission.

## Setup
Requires Python 3.10 or newer.

```bash
git clone https://github.com/tsujik2024/epub-translator.git
cd epub-translator
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install .
cp .env.example .env           # then add a Gemini or Claude API key
epub-translator serve          # open http://localhost:3000
```

Command line:

```bash
epub-translator translate book.epub --to es
epub-translator translate book.epub --to es --demo   # practice run: no translation, no API key
```

## AI services
- **Gemini** (default): get a free key at https://aistudio.google.com/apikey and set `GEMINI_API_KEY`.
  Daily request limits apply; see your AI Studio rate limit page. If they run out, run the same book
  again the next day from the same folder. Google may use free-tier content to improve its products.
- **Claude**: paid. Set `ANTHROPIC_API_KEY` and choose it on the page or pass `--provider claude`.

For a higher daily limit, set `GEMINI_MODEL=gemini-3.5-flash-lite` (lower quality). Changing the
model starts the book over.

## Compare mode (optional)
Google Translate and Microsoft Translator each draft every passage, then Gemini or Claude writes
the final version from the original, the drafts and the glossary. Add one or both keys to `.env`
(see `.env.example`), then tick the box on the page or pass `--compare`.

Your text goes to every service you enable. Their free allowances are limited and can change, and
usage beyond them may be billed, so check your account.

## Glossary
Before translating, the book is read once to list names and recurring terms, which keeps them
consistent. Characters get a short note (gender, relationships, forms of address) to help with
pronouns, and each request includes the text just before it as context. This adds to the API cost.
Notes come from the whole book, so check them if it has a twist such as a hidden identity. To change a term, edit the downloaded glossary and run:

```bash
epub-translator translate book.epub --to es --glossary book.es.glossary.json
```

A changed glossary retranslates the whole book.

## Notes and limits
- Your book's text is sent to the AI provider, and API usage is billed to your key.
- DRM-protected books are not supported. Text inside images is not translated.
- The server is for your own computer only. Do not expose it to the internet.

## Development
```bash
pip install -e ".[dev]"
pytest
cd web && npm install && npm run build   # only after editing web/app.ts
```
The compiled `app.js` is committed so users don't need Node.js.

## License
MIT
