"""Metadata helpers: title/artist cleanup, cover art, and tag writing."""
import re
import subprocess
from pathlib import Path

from mutagen.id3 import ID3, ID3NoHeaderError, TIT2, TPE1, TALB, TDRC, COMM, USLT, APIC
from mutagen.mp4 import MP4, MP4Cover

_NOISE = re.compile(
    r"\s*[\(\[][^\)\]]*\b(official|lyrics?|lyric video|audio|video|music video|hd|hq|4k|visuali[sz]er|"
    r"remaster(ed)?|explicit|clip officiel)\b[^\)\]]*[\)\]]",
    re.I,
)


def clean_title(title: str) -> str:
    out = _NOISE.sub("", title or "").strip(" -–|")
    return out or (title or "").strip()


def clean_channel(name: str) -> str:
    name = re.sub(r"\s*-\s*Topic$", "", name or "")
    name = re.sub(r"\s*VEVO$", "", name, flags=re.I)
    return name.strip()


def derive_tags(info: dict) -> dict:
    """Map extractor info -> tag dict. Prefers structured music fields, then 'Artist - Title'."""
    raw_title = info.get("title") or "Unknown"
    title = clean_title(raw_title)
    artist = info.get("artist") or None
    if info.get("track"):
        title = info["track"]
    if not artist:
        m = re.match(r"^(.+?)\s+[-–—]\s+(.+)$", title)
        if m and not info.get("track"):
            artist, title = m.group(1).strip(), m.group(2).strip()
    if not artist:
        artist = clean_channel(info.get("channel") or info.get("uploader") or "")
    else:
        artist = artist.split(",")[0].strip() if info.get("artist") else artist
    date = info.get("release_year") or (info.get("upload_date") or "")[:4] or None
    return {
        "title": title,
        "artist": artist or "Unknown",
        "album": info.get("album") or None,
        "year": str(date) if date else None,
        "comment": info.get("webpage_url") or "",
    }


def make_cover(src: Path, dest: Path) -> bool:
    """Center-crop thumbnail to a square JPEG. Returns False on failure."""
    r = subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-i", str(src),
         "-vf", "crop='min(iw,ih)':'min(iw,ih)'", "-frames:v", "1", "-q:v", "2", str(dest)],
        capture_output=True,
    )
    return r.returncode == 0 and dest.exists()


def write_mp3_tags(path: Path, tags: dict, cover: bytes | None, lyrics: str | None):
    try:
        id3 = ID3(path)
    except ID3NoHeaderError:
        id3 = ID3()
    id3.delete()
    id3.add(TIT2(encoding=3, text=tags["title"]))
    id3.add(TPE1(encoding=3, text=tags["artist"]))
    if tags.get("album"):
        id3.add(TALB(encoding=3, text=tags["album"]))
    if tags.get("year"):
        id3.add(TDRC(encoding=3, text=tags["year"]))
    id3.add(COMM(encoding=3, lang="eng", desc="", text=tags["comment"]))
    if lyrics:
        id3.add(USLT(encoding=3, lang="eng", desc="", text=lyrics))
    if cover:
        id3.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="Cover", data=cover))
    id3.save(path, v2_version=3)


def write_mp4_tags(path: Path, tags: dict, cover: bytes | None, lyrics: str | None):
    mp4 = MP4(path)
    mp4["\xa9nam"] = tags["title"]
    mp4["\xa9ART"] = tags["artist"]
    mp4["\xa9cmt"] = tags["comment"]
    if tags.get("album"):
        mp4["\xa9alb"] = tags["album"]
    if tags.get("year"):
        mp4["\xa9day"] = tags["year"]
    if lyrics:
        mp4["\xa9lyr"] = lyrics
    if cover:
        mp4["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
    mp4.save()
