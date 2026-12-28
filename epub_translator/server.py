import asyncio
import json
import logging
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.trustedhost import TrustedHostMiddleware

from .ensemble import build_translator
from .epub import Cancelled, Progress, translate_epub
from .translator import LANGUAGES, PROVIDERS, DemoTranslator, QuotaExhausted, Translator

STATIC = Path(__file__).parent / "static"
MAX_UPLOAD = 50 * 1024 * 1024

app = FastAPI()
# Blocks DNS rebinding, which would let another website spend your API credit.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.middleware("http")
async def same_origin_only(request: Request, call_next):
    origin = request.headers.get("origin")
    if origin and origin != f"http://{request.headers.get('host')}":
        return JSONResponse({"detail": "Forbidden"}, status_code=403)
    return await call_next(request)


@dataclass
class Job:
    status: str = "running"
    done: int = 0
    total: int = 0
    file: str = ""
    stage: str = "translating"
    failed: int = 0
    error: str = ""
    samples: list[tuple[str, str]] = field(default_factory=list)
    result: bytes | None = None
    glossary: dict = field(default_factory=dict)
    cancel: threading.Event = field(default_factory=threading.Event)

    def update(self, progress: Progress) -> None:
        self.done, self.total, self.file = progress.done, progress.total, progress.file
        self.stage = progress.stage
        if progress.sample:
            self.samples = [progress.sample, *self.samples][:5]

    def snapshot(self) -> str:
        keys = ("status", "stage", "done", "total", "file", "failed", "error", "samples", "glossary")
        return json.dumps({key: getattr(self, key) for key in keys})


jobs: dict[str, Job] = {}


def run_job(job: Job, data: bytes, translator: Translator, lang: str) -> None:
    try:
        result = translate_epub(
            data,
            translator,
            lang,
            cache_dir=None if translator.cache_id == "demo" else Path(".cache"),
            on_progress=job.update,
            cancel=job.cancel,
        )
    except Cancelled:
        job.status = "cancelled"
    except QuotaExhausted as error:
        job.error, job.status = str(error), "error"
    except Exception as error:
        # Thread boundary: without this the page would show "running" forever.
        logging.exception("Translation failed")
        job.error, job.status = str(error), "error"
    else:
        job.result, job.failed, job.glossary = result.data, result.failed, result.glossary
        job.status = "finished"


def get_job(job_id: str) -> Job:
    if job_id not in jobs:
        raise HTTPException(404, "Job not found")
    return jobs[job_id]


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html")


@app.get("/languages")
def languages():
    return LANGUAGES


@app.post("/jobs", status_code=202)
async def create_job(
    request: Request, to: str, provider: str = "gemini", compare: bool = False, demo: bool = False
):
    if to not in LANGUAGES or provider not in PROVIDERS:
        raise HTTPException(400, "Unknown language or AI service")
    try:
        translator = (
            DemoTranslator(delay=0.4) if demo else build_translator(provider, to, compare)
        )
    except RuntimeError as error:
        raise HTTPException(400, str(error)) from error

    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "File is larger than 50 MB.")

    job_id, job = uuid.uuid4().hex, Job()
    jobs[job_id] = job
    threading.Thread(target=run_job, args=(job, bytes(data), translator, to), daemon=True).start()
    return {"id": job_id}


@app.get("/jobs/{job_id}/events")
def events(job_id: str):
    job = get_job(job_id)

    async def stream():
        last = ""
        while True:
            current = job.snapshot()
            if current != last:
                yield f"data: {current}\n\n"
                last = current
            if json.loads(current)["status"] != "running":
                return
            await asyncio.sleep(0.3)

    return StreamingResponse(stream(), media_type="text/event-stream")


@app.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str):
    get_job(job_id).cancel.set()
    return {}


@app.get("/jobs/{job_id}/download")
def download(job_id: str):
    result = get_job(job_id).result
    if result is None:
        raise HTTPException(404, "Not ready")
    headers = {"Content-Disposition": "attachment"}
    return Response(result, media_type="application/epub+zip", headers=headers)


app.mount("/static", StaticFiles(directory=STATIC), name="static")
