import html
import os
import re
import time

import httpx

from .translator import (
    LANGUAGES,
    PROMPT,
    PROVIDERS,
    Glossary,
    LLMTranslator,
    QuotaExhausted,
)

EDITOR_PROMPT = PROMPT + (
    " The input also has drafts from machine translation services, under the same keys. The "
    "passages are the authority: judge each draft against the original, keep what is accurate and "
    "natural, fix mistakes and omissions, and write the version closest to the author's meaning "
    "and tone. Drafts lack placeholder tags and may ignore the glossary; your answer must not."
)

# Both services cap how many strings one request may hold.
CHUNK = 100


def post(service: str, url: str, **request) -> dict | list:
    for attempt in range(4):
        response = httpx.post(url, timeout=60, **request)
        if response.status_code not in (429, 500, 503):
            break
        time.sleep(5 * 2**attempt)
    else:
        raise QuotaExhausted(f"{service} keeps refusing requests. Run the same book again later.")
    if response.is_error:
        # Usually a wrong key, an API that isn't enabled, or a used-up allowance.
        raise RuntimeError(f"{service} error {response.status_code}: {response.text[:300]}")
    return response.json()


def google_draft(texts: list[str], lang: str) -> list[str]:
    reply = post(
        "Google Translate",
        "https://translation.googleapis.com/language/translate/v2",
        headers={"X-goog-api-key": os.environ["GOOGLE_TRANSLATE_API_KEY"]},
        json={"q": texts, "target": "zh-CN" if lang == "zh" else lang, "format": "text"},
    )
    return [html.unescape(t["translatedText"]) for t in reply["data"]["translations"]]


def microsoft_draft(texts: list[str], lang: str) -> list[str]:
    headers = {"Ocp-Apim-Subscription-Key": os.environ["MICROSOFT_TRANSLATOR_KEY"]}
    if region := os.getenv("MICROSOFT_TRANSLATOR_REGION"):
        headers["Ocp-Apim-Subscription-Region"] = region
    reply = post(
        "Microsoft Translator",
        "https://api.cognitive.microsofttranslator.com/translate",
        params={"api-version": "3.0", "to": "zh-Hans" if lang == "zh" else lang},
        headers=headers,
        json=[{"Text": text} for text in texts],
    )
    return [item["translations"][0]["text"] for item in reply]


SERVICES = {
    "google": ("GOOGLE_TRANSLATE_API_KEY", google_draft),
    "microsoft": ("MICROSOFT_TRANSLATOR_KEY", microsoft_draft),
}


class EnsembleTranslator:
    def __init__(self, editor: LLMTranslator, lang: str):
        self.services = {name: draft for name, (key, draft) in SERVICES.items() if os.getenv(key)}
        if not self.services:
            keys = " or ".join(key for key, _ in SERVICES.values())
            raise RuntimeError(f"Compare mode needs {keys} in your .env file.")
        self.editor, self.lang = editor, lang
        self.batch_chars, self.batch_items = editor.batch_chars, editor.batch_items
        self.glossary_chars = editor.glossary_chars
        self.cache_id = "+".join([editor.cache_id, *self.services])
        # Retried batches must not spend the services' character allowance twice.
        self.drafted: dict[tuple[str, str], str] = {}

    def extract_terms(self, text: str, known: Glossary) -> Glossary:
        return self.editor.extract_terms(text, known)

    def translate(
        self, items: dict[str, str], glossary: Glossary, context: list[dict[str, str]]
    ) -> dict[str, str]:
        texts = {key: html.unescape(re.sub(r"<[^>]*>", "", value)) for key, value in items.items()}
        drafts = {name: self._draft(name, texts) for name in self.services}
        payload = {"glossary": glossary, "context": context, "passages": items, "drafts": drafts}
        return self.editor._ask(EDITOR_PROMPT, payload)

    def _draft(self, name: str, texts: dict[str, str]) -> dict[str, str]:
        missing = list({t for t in texts.values() if (name, t) not in self.drafted})
        for start in range(0, len(missing), CHUNK):
            chunk = missing[start : start + CHUNK]
            for text, draft in zip(chunk, self.services[name](chunk, self.lang), strict=True):
                self.drafted[name, text] = draft
        return {key: self.drafted[name, text] for key, text in texts.items()}


def build_translator(provider: str, lang: str, compare: bool = False):
    translator = PROVIDERS[provider](LANGUAGES[lang])
    return EnsembleTranslator(translator, lang) if compare else translator
