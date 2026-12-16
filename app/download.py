"""Source-agnostic fetch/convert: picks the site-extractor library (supported sites / page scraping) or a direct-file path."""
import re
import shutil
from pathlib import Path
from typing import Callable

import httpx
import yt_dlp
from yt_dlp.extractor import gen_extractor_classes

from . import direct, tagging
from .lyrics import extract_lyrics
from .safety import UnsafeURL, assert_public

MAX_DURATION = 20 * 60  # seconds; overridden by main
# extract_flat: for playlist/collection links, list entries without resolving each one (so rejecting is instant)
_BASE = {"quiet": True, "no_warnings": True, "noplaylist": True, "js_runtimes": {"node": {}},
         "extract_flat": "in_playlist", "playlistend": 1}
_IMG_EXT = {".jpg", ".jpeg", ".png", ".webp"}
_EXTRACTORS = [ie for ie in gen_extractor_classes() if ie.ie_key() != "Generic"]


class DownloadError(Exception):
    pass


# ---------- tool selection ----------

def pick_tool(url: str) -> dict:
    """Decide how to fetch `url`.

    - a site-specific extractor matches              -> "site"
    - the URL is itself an audio/video file          -> "direct"
    - anything else (e.g. a page with embedded media) -> the generic extractor ("site")
    """
    try:
        assert_public(url)
    except UnsafeURL as e:
        raise DownloadError(str(e))
    for ie in _EXTRACTORS:
        try:
            if ie.suitable(url):
                return {"tool": "site", "via": "extractor"}
        except Exception:
            continue
    try:
        final, ctype = direct.resolve(url)
        if direct.looks_like_media(final, ctype):
            return {"tool": "direct", "via": ctype or direct.ext_of(final), "final_url": final}
    except UnsafeURL as e:
        raise DownloadError(str(e))
    except (direct.DirectError, httpx.HTTPError):
        pass  # let the generic extractor try and report its own error
    return {"tool": "site", "via": "generic"}


def _clean_err(e) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", str(e)).replace("ERROR: ", "")[:300]


def _check_duration(duration, is_live, max_duration):
    if is_live:
        raise DownloadError("Live streams aren't supported")
    if duration and duration > max_duration:
        raise DownloadError(f"That's {int(duration) // 60} min long (limit {max_duration // 60} min)")


def _require_single(info: dict) -> None:
    if info.get("_type") in ("playlist", "multi_video") or info.get("entries"):
        raise DownloadError("That link is a playlist/collection - paste a link to a single item")


def _is_video_fmt(f: dict) -> bool:
    if f.get("vcodec") == "none":
        return False
    return bool(f.get("height") or f.get("vcodec") or f.get("ext") in {e.lstrip(".") for e in direct.VIDEO_EXT})


def _site_kind(info: dict) -> str:
    return "video" if any(_is_video_fmt(f) for f in (info.get("formats") or [info])) else "audio"


# ---------- lookup ----------

def probe(url: str, max_duration: int = MAX_DURATION) -> dict:
    """Look the URL up (no download). Returns what the UI needs, including audio-vs-video."""
    tool = pick_tool(url)
    if tool["tool"] == "direct":
        try:
            m = direct.ffprobe(tool["final_url"])
        except (direct.DirectError, UnsafeURL) as e:
            raise DownloadError(str(e))
        _check_duration(m["duration"], False, max_duration)
        return {"tool": "direct file", "kind": m["kind"], "title": m["title"], "channel": m["artist"],
                "duration": m["duration"], "thumbnail": None,
                "heights": [m["height"]] if m["height"] else []}
    try:
        with yt_dlp.YoutubeDL({**_BASE, "skip_download": True}) as ydl:
            info = ydl.extract_info(url, download=False)
    except yt_dlp.utils.DownloadError as e:
        raise DownloadError(_clean_err(e))
    _require_single(info)
    _check_duration(info.get("duration"), info.get("is_live"), max_duration)
    kind = _site_kind(info)
    heights = sorted({f["height"] for f in info.get("formats", []) if f.get("height") and _is_video_fmt(f)}, reverse=True)
    return {"tool": f"site ({tool['via']})", "kind": kind, "title": info.get("title"),
            "channel": info.get("channel") or info.get("uploader"), "duration": info.get("duration"),
            "thumbnail": info.get("thumbnail"), "heights": heights if kind == "video" else []}


# ---------- download + convert + tag ----------

def _safe_name(s: str) -> str:
    s = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", s).strip(" .")
    return s[:120] or "download"


def _finish(media: Path, ext: str, info: dict, thumb: Path | None, workdir: Path,
            on_progress, lyrics: str | None) -> Path:
    on_progress("tagging", None)
    tags = tagging.derive_tags(info)
    cover = None
    if thumb and thumb.exists():
        cover_path = workdir / "cover.jpg"
        if tagging.make_cover(thumb, cover_path):
            cover = cover_path.read_bytes()
    (tagging.write_mp3_tags if ext == "mp3" else tagging.write_mp4_tags)(media, tags, cover, lyrics)
    final = workdir / f"{_safe_name(tags['artist'] + ' - ' + tags['title'])}.{ext}"
    media.rename(final)
    for p in workdir.iterdir():  # drop thumbnails / temp files
        if p != final:
            p.unlink(missing_ok=True) if p.is_file() else shutil.rmtree(p, ignore_errors=True)
    return final


def run_job(url: str, fmt: str, height: int | None, workdir: Path,
            on_progress: Callable[[str, float | None], None], max_duration: int = MAX_DURATION,
            meta: dict | None = None) -> Path:
    """Fetch -> convert -> tag. Returns the final file inside workdir. `meta` receives tool/kind for logging."""
    meta = meta if meta is not None else {}
    workdir.mkdir(parents=True, exist_ok=True)
    tool = pick_tool(url)
    meta["tool"] = f"{tool['tool']}:{tool['via']}"
    if tool["tool"] == "direct":
        return _run_direct(url, tool["final_url"], fmt, workdir, on_progress, max_duration, meta)
    return _run_site(url, fmt, height, workdir, on_progress, max_duration, meta)


def _run_site(url, fmt, height, workdir, on_progress, max_duration, meta) -> Path:
    def hook(d):
        if d["status"] == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate")
            on_progress("downloading", d["downloaded_bytes"] / total * 100 if total else None)
        elif d["status"] == "finished":
            on_progress("converting", None)

    opts = {**_BASE, "outtmpl": str(workdir / "source.%(ext)s"), "writethumbnail": True, "progress_hooks": [hook]}
    if fmt == "mp3":
        opts["format"] = "bestaudio/best"
        opts["postprocessors"] = [{"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "192"}]
    else:
        h = f"[height<={height}]" if height else ""
        opts["format"] = f"bv*{h}[vcodec^=avc1]+ba[ext=m4a]/bv*{h}+ba/b{h}/b"
        opts["merge_output_format"] = "mp4"
    try:
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
            _require_single(info)
            _check_duration(info.get("duration"), info.get("is_live"), max_duration)
            meta["kind"] = kind = _site_kind(info)
            if fmt == "mp4" and kind == "audio":
                raise DownloadError("That link is audio-only - choose MP3")
            ydl.process_ie_result(info, download=True)
    except yt_dlp.utils.DownloadError as e:
        raise DownloadError(_clean_err(e))

    media = workdir / f"source.{fmt}"
    if not media.exists():
        raise DownloadError("Conversion produced no file")
    thumb = next((p for p in workdir.iterdir() if p.suffix.lower() in _IMG_EXT), None)
    return _finish(media, fmt, info, thumb, workdir, on_progress, extract_lyrics(info.get("description")))


def _run_direct(orig_url, final_url, fmt, workdir, on_progress, max_duration, meta) -> Path:
    try:
        m = direct.ffprobe(final_url)
        meta["kind"] = m["kind"]
        _check_duration(m["duration"], False, max_duration)
        if fmt == "mp4" and m["kind"] == "audio":
            raise DownloadError("That file is audio-only - choose MP3")
        raw = workdir / f"source_raw{direct.ext_of(final_url) or '.bin'}"
        direct.download(final_url, raw, on_progress)
        on_progress("converting", None)
        out = workdir / f"source.{fmt}"
        (direct.to_mp3 if fmt == "mp3" else direct.to_mp4)(raw, out, m)
        thumb = workdir / "frame.jpg"
        direct.extract_frame(raw, thumb, video=m["kind"] == "video")
    except (direct.DirectError, UnsafeURL, httpx.HTTPError) as e:
        raise DownloadError(str(e) or e.__class__.__name__)
    info = {"title": m["title"], "artist": m["artist"], "album": m["album"], "release_year": m["year"],
            "webpage_url": orig_url}
    return _finish(out, fmt, info, thumb, workdir, on_progress, None)
