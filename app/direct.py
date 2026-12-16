"""Direct media-file handling: HTTP fetch with SSRF-checked redirects, ffprobe, ffmpeg conversion."""
import json
import subprocess
from pathlib import Path
from urllib.parse import urljoin, urlparse, unquote

import httpx

from .safety import assert_public

AUDIO_EXT = {".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".oga", ".opus", ".wma", ".aiff", ".aif"}
VIDEO_EXT = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".flv", ".wmv", ".mpg", ".mpeg", ".ts", ".3gp"}
MEDIA_EXT = AUDIO_EXT | VIDEO_EXT
UA = "mediaDownloader/1.0 (personal media converter)"


class DirectError(Exception):
    pass


def ext_of(url: str) -> str:
    return Path(urlparse(url).path).suffix.lower()


def _client() -> httpx.Client:
    return httpx.Client(headers={"User-Agent": UA}, timeout=httpx.Timeout(15, read=60))


def _request(client: httpx.Client, method: str, url: str):
    """Send a request, following redirects manually so every hop is SSRF-checked."""
    for _ in range(6):
        assert_public(url)
        resp = client.send(client.build_request(method, url), stream=True, follow_redirects=False)
        if resp.is_redirect:
            loc = resp.headers.get("location")
            resp.close()
            if not loc:
                raise DirectError("Bad redirect")
            url = urljoin(url, loc)
            continue
        return resp, url
    raise DirectError("Too many redirects")


def resolve(url: str) -> tuple[str, str]:
    """Return (final_url, content_type) after redirects (HEAD, falling back to GET headers)."""
    with _client() as c:
        resp, final = _request(c, "HEAD", url)
        if resp.status_code >= 400:
            resp.close()
            resp, final = _request(c, "GET", url)
        status, ctype = resp.status_code, resp.headers.get("content-type", "").split(";")[0].strip().lower()
        resp.close()
    if status >= 400:
        raise DirectError(f"Server returned HTTP {status}")
    return final, ctype


def looks_like_media(final_url: str, ctype: str) -> bool:
    ext = ext_of(final_url)
    if ext in (".m3u8", ".mpd") or "mpegurl" in ctype or "dash+xml" in ctype:
        return False  # streaming manifests: leave to the site extractor
    if ctype.startswith(("audio/", "video/")) or ctype == "application/ogg":
        return True
    if ctype.startswith("text/") or ctype in ("application/json", "application/xhtml+xml"):
        return False
    return ext in MEDIA_EXT  # octet-stream / unknown type: trust the extension


def ffprobe(url: str) -> dict:
    """Probe a media URL and summarise what's in it."""
    assert_public(url)
    cmd = ["ffprobe", "-v", "error", "-protocol_whitelist", "http,https,tcp,tls,crypto",
           "-user_agent", UA, "-print_format", "json", "-show_format", "-show_streams", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        data = json.loads(r.stdout or "{}")
    except (subprocess.TimeoutExpired, json.JSONDecodeError):
        raise DirectError("Couldn't read that file as audio/video")
    return summarize(data, url)


def summarize(data: dict, url: str) -> dict:
    streams = data.get("streams") or []
    vids = [s for s in streams if s.get("codec_type") == "video" and not (s.get("disposition") or {}).get("attached_pic")]
    auds = [s for s in streams if s.get("codec_type") == "audio"]
    if not vids and not auds:
        raise DirectError("No audio or video found at that link")
    fmt = data.get("format") or {}
    tags = {k.lower(): v for k, v in (fmt.get("tags") or {}).items()}
    stem = unquote(Path(urlparse(url).path).stem).replace("_", " ").strip()
    try:
        duration = int(float(fmt.get("duration") or 0))
    except ValueError:
        duration = 0
    return {
        "kind": "video" if vids else "audio",
        "height": vids[0].get("height") if vids else None,
        "vcodec": vids[0].get("codec_name") if vids else None,
        "acodec": auds[0].get("codec_name") if auds else None,
        "duration": duration,
        "title": tags.get("title") or stem or "Download",
        "artist": tags.get("artist") or tags.get("album_artist"),
        "album": tags.get("album"),
        "year": (tags.get("date") or tags.get("year") or "")[:4] or None,
    }


def download(url: str, dest: Path, on_progress) -> None:
    with _client() as c:
        resp, _ = _request(c, "GET", url)
        try:
            if resp.status_code >= 400:
                raise DirectError(f"Server returned HTTP {resp.status_code}")
            total = int(resp.headers.get("content-length") or 0)
            done = 0
            with open(dest, "wb") as f:
                for chunk in resp.iter_bytes(256 * 1024):
                    f.write(chunk)
                    done += len(chunk)
                    on_progress("downloading", done / total * 100 if total else None)
        finally:
            resp.close()


def _ffmpeg(*args) -> bool:
    r = subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *args], capture_output=True)
    return r.returncode == 0


def to_mp3(src: Path, out: Path, info: dict) -> None:
    codec = ["-c:a", "copy"] if info["acodec"] == "mp3" else ["-c:a", "libmp3lame", "-b:a", "192k"]
    if not _ffmpeg("-i", str(src), "-vn", *codec, str(out)):
        raise DirectError("Audio conversion failed")


def to_mp4(src: Path, out: Path, info: dict) -> None:
    can_copy = info["vcodec"] == "h264" and info["acodec"] in (None, "aac", "mp3")
    if can_copy and _ffmpeg("-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
                            "-movflags", "+faststart", str(out)):
        return
    if not _ffmpeg("-i", str(src), "-map", "0:v:0", "-map", "0:a:0?", "-c:v", "libx264", "-preset", "veryfast",
                   "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k",
                   "-movflags", "+faststart", str(out)):
        raise DirectError("Video conversion failed")


def extract_frame(src: Path, dest: Path, video: bool) -> bool:
    """Embedded cover (audio) or a frame ~1s in (video)."""
    seek = ["-ss", "1"] if video else []
    return _ffmpeg(*seek, "-i", str(src), "-an", "-frames:v", "1", str(dest)) and dest.exists()
