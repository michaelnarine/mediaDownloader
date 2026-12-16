import logging
import os
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import download
from .safety import UnsafeURL, assert_public
from .urlnorm import normalize

ROOT = Path(__file__).resolve().parent.parent
DOWNLOADS = Path(os.environ.get("MEDIADL_DOWNLOADS", ROOT / "downloads"))
MAX_DURATION = int(os.environ.get("MEDIADL_MAX_MINUTES", "20")) * 60
TTL = int(os.environ.get("MEDIADL_TTL_MINUTES", "60")) * 60  # undownloaded files expire after this
WORKERS = int(os.environ.get("MEDIADL_WORKERS", "2"))
LOGS = Path(os.environ.get("MEDIADL_LOGS", ROOT / "logs"))

MAX_LOG_LINES = int(os.environ.get("MEDIADL_LOG_LINES", "1000"))


class LastNLinesHandler(logging.Handler):
    """Appends one line per record; keeps only the most recent `max_lines` lines in the file."""

    def __init__(self, path: Path, max_lines: int):
        super().__init__()
        self.path, self.max_lines = path, max_lines
        self.count = sum(1 for _ in open(path, encoding="utf-8")) if path.exists() else 0

    def emit(self, record):
        try:
            line = self.format(record).replace("\r", " ").replace("\n", " | ")
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            self.count += 1
            if self.count > self.max_lines:
                lines = self.path.read_text(encoding="utf-8").splitlines(keepends=True)[-self.max_lines:]
                tmp = self.path.with_suffix(".tmp")
                tmp.write_text("".join(lines), encoding="utf-8")
                tmp.replace(self.path)
                self.count = len(lines)
        except Exception:
            self.handleError(record)


LOGS.mkdir(parents=True, exist_ok=True)
log = logging.getLogger("mediadownloader")
log.setLevel(logging.INFO)
if not log.handlers:
    _h = LastNLinesHandler(LOGS / "mediadownloader.log", MAX_LOG_LINES)
    _h.setFormatter(logging.Formatter("%(asctime)s %(levelname)-5s %(message)s"))
    log.addHandler(_h)
    log.addHandler(logging.StreamHandler())  # also echo to the terminal

app = FastAPI(title="Media Downloader")
pool = ThreadPoolExecutor(max_workers=WORKERS)
lock = threading.Lock()


@dataclass
class Job:
    id: str
    url: str
    fmt: str
    height: int | None
    ip: str = "?"
    status: str = "queued"  # queued | downloading | converting | tagging | ready | error
    percent: float | None = None
    error: str | None = None
    path: Path | None = None
    created: float = field(default_factory=time.time)

    def public(self):
        return {"id": self.id, "status": self.status, "percent": self.percent, "error": self.error,
                "filename": self.path.name if self.path else None}


jobs: dict[str, Job] = {}


def remove_job(job_id: str, reason: str = "removed"):
    with lock:
        job = jobs.pop(job_id, None)
    if job:
        log.info("job=%s DELETED reason=%s file=%s", job_id[:8], reason, job.path.name if job.path else "-")
    shutil.rmtree(DOWNLOADS / job_id, ignore_errors=True)


def _janitor():
    while True:
        time.sleep(300)
        cutoff = time.time() - TTL
        for j in list(jobs.values()):
            if j.created < cutoff and j.status in ("ready", "error"):
                remove_job(j.id, "expired")
        for d in DOWNLOADS.iterdir():  # orphaned dirs
            if d.is_dir() and d.name not in jobs and d.stat().st_mtime < cutoff:
                log.info("orphan dir %s DELETED reason=expired", d.name[:8])
                shutil.rmtree(d, ignore_errors=True)


@app.on_event("startup")
def _startup():
    leftovers = len(list(DOWNLOADS.iterdir())) if DOWNLOADS.exists() else 0
    shutil.rmtree(DOWNLOADS, ignore_errors=True)  # nothing survives a restart
    log.info("STARTUP workers=%d max_minutes=%d ttl_min=%d wiped_leftovers=%d", WORKERS, MAX_DURATION // 60, TTL // 60, leftovers)
    DOWNLOADS.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=_janitor, daemon=True).start()


def _norm(url: str) -> str:
    try:
        norm = normalize(url)
        assert_public(norm)
        return norm
    except (ValueError, UnsafeURL) as e:  # UnsafeURL is a ValueError too
        raise HTTPException(400, str(e))


@app.get("/api/info")
def info(url: str, request: Request):
    ip = request.client.host if request.client else "?"
    try:
        norm = _norm(url)
    except HTTPException as e:
        log.warning("LOOKUP rejected ip=%s url=%r reason=%s", ip, url[:200], e.detail)
        raise
    try:
        result = download.probe(norm, MAX_DURATION)
        log.info("LOOKUP ok ip=%s url=%s tool=%s kind=%s title=%r", ip, norm, result["tool"], result["kind"], result["title"])
        return result
    except download.DownloadError as e:
        log.warning("LOOKUP failed ip=%s url=%s error=%s", ip, norm, e)
        raise HTTPException(422, str(e))


class JobReq(BaseModel):
    url: str
    format: str = "mp3"
    height: int | None = None


def _work(job: Job):
    def progress(status, pct):
        job.status, job.percent = status, pct

    t0 = time.time()
    meta: dict = {}
    log.info("job=%s STARTED", job.id[:8])
    try:
        job.path = download.run_job(job.url, job.fmt, job.height, DOWNLOADS / job.id, progress, MAX_DURATION, meta)
        job.status, job.percent = "ready", 100
        log.info("job=%s CREATED tool=%s kind=%s file=%r size=%.1fMB took=%.1fs", job.id[:8], meta.get("tool"),
                 meta.get("kind"), job.path.name, job.path.stat().st_size / 1e6, time.time() - t0)
    except Exception as e:  # surface any failure to the UI
        job.status, job.error = "error", str(e) or e.__class__.__name__
        log.error("job=%s FAILED tool=%s took=%.1fs error=%s", job.id[:8], meta.get("tool"), time.time() - t0, job.error)
        shutil.rmtree(DOWNLOADS / job.id, ignore_errors=True)


@app.post("/api/jobs")
def create_job(req: JobReq, request: Request):
    ip = request.client.host if request.client else "?"
    if req.format not in ("mp3", "mp4"):
        raise HTTPException(400, "format must be mp3 or mp4")
    try:
        norm = _norm(req.url)
    except HTTPException as e:
        log.warning("REQUEST rejected ip=%s url=%r reason=%s", ip, req.url[:200], e.detail)
        raise
    job = Job(uuid.uuid4().hex, norm, req.format, req.height, ip)
    log.info("job=%s REQUESTED ip=%s url=%s format=%s height=%s", job.id[:8], ip, norm, req.format, req.height or "best")
    with lock:
        jobs[job.id] = job
    pool.submit(_work, job)
    return job.public()


def _get(job_id: str) -> Job:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "Job not found (it may have been downloaded or expired)")
    return job


@app.get("/api/jobs/{job_id}")
def job_status(job_id: str):
    return _get(job_id).public()


class LoggedFileResponse(FileResponse):
    """FileResponse that logs bytes sent per request and deletes the job after a completed full transfer."""

    def __init__(self, *a, job_id: str, ip: str, rng: str, delete_after: bool, **kw):
        super().__init__(*a, **kw)
        self.job_id, self.ip, self.rng, self.delete_after = job_id, ip, rng, delete_after

    async def __call__(self, scope, receive, send):
        st = {"status": None, "length": None, "sent": 0, "counted": True}

        async def counting_send(msg):
            if msg["type"] == "http.response.start":
                st["status"] = msg["status"]
                for k, v in msg.get("headers", []):
                    if k.lower() == b"content-length":
                        st["length"] = int(v)
            elif msg["type"] == "http.response.body":
                st["sent"] += len(msg.get("body", b""))
            elif msg["type"] == "http.response.pathsend":
                st["counted"] = False  # server sends the file itself; bytes unknown
            await send(msg)

        def summary():
            sent = st["sent"] if st["counted"] else "n/a"
            return (f"job={self.job_id[:8]} ip={self.ip} range={self.rng!r} status={st['status']} "
                    f"sent={sent}/{st['length']} bytes")

        try:
            await super().__call__(scope, receive, counting_send)
        except BaseException as e:  # client disconnected / cancelled mid-transfer
            log.warning("DOWNLOAD aborted %s (%s) - file kept", summary(), e.__class__.__name__)
            raise
        complete = (not st["counted"]) or st["sent"] == st["length"]
        log.info("DOWNLOAD %s %s", "finished" if complete else "INCOMPLETE", summary())
        if complete and self.delete_after:
            remove_job(self.job_id, "downloaded")


@app.get("/api/jobs/{job_id}/file")
def job_file(job_id: str, request: Request):
    job = _get(job_id)
    if job.status != "ready" or not job.path or not job.path.exists():
        raise HTTPException(409, "File not ready")
    # Delete after a full transfer. A partial Range request (resume) must not delete.
    rng = request.headers.get("range", "")
    partial = rng.startswith("bytes=") and not rng.rstrip().endswith("-")
    ip = request.client.host if request.client else "?"
    log.info("job=%s DOWNLOAD started ip=%s range=%r file=%r", job_id[:8], ip, rng or "none", job.path.name)
    media = "audio/mpeg" if job.fmt == "mp3" else "video/mp4"
    return LoggedFileResponse(job.path, media_type=media, filename=job.path.name,
                              job_id=job_id, ip=ip, rng=rng or "none", delete_after=not partial)


@app.middleware("http")
async def no_stale_pages(request: Request, call_next):
    resp = await call_next(request)
    if not request.url.path.startswith("/api/"):
        resp.headers["Cache-Control"] = "no-cache"  # always revalidate the page; unchanged files still return 304
    return resp


app.mount("/", StaticFiles(directory=ROOT / "static", html=True), name="static")
