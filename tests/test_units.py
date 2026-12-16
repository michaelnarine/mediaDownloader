import pytest
from app.urlnorm import normalize
from app.lyrics import extract_lyrics
from app.tagging import clean_title, derive_tags
from app.download import DownloadError, _require_single

V = "https://example.com/watch?id=1"


def test_normalize():
    assert normalize("https://example.com/a/b?x=1#frag") == "https://example.com/a/b?x=1"
    assert normalize("example.com/a.mp3") == "https://example.com/a.mp3"
    for bad in ("", "   ", "ftp://x.com/a.mp3", "file:///etc/passwd", "https://"):
        with pytest.raises(ValueError):
            normalize(bad)


def test_playlist_rejected():
    for info in ({"_type": "playlist"}, {"_type": "multi_video"}, {"entries": [{}]}):
        with pytest.raises(DownloadError, match="single item"):
            _require_single(info)
    _require_single({"_type": "video", "title": "x"})


def test_lyrics_with_header_stops_at_boilerplate():
    d = "Great song!\n\nLyrics:\nline one\nline two\nline three\n\nline four\nline five\nline six\n\nFollow me on Instagram @x\nhttps://x.com"
    out = extract_lyrics(d)
    assert out.startswith("line one") and "six" in out and "Follow" not in out


def test_lyrics_none_for_plain_description():
    assert extract_lyrics("Official video.\nStream now: https://spotify.com/x\nFollow @artist") is None
    assert extract_lyrics(None) is None
    assert extract_lyrics("Lyrics:\nonly\ntwo") is None


def test_title_cleanup_and_split():
    assert clean_title("Song Name (Official Video)") == "Song Name"
    t = derive_tags({"title": "Daft Punk - One More Time (Official Audio)", "channel": "Daft Punk - Topic",
                     "webpage_url": V, "upload_date": "20010301"})
    assert (t["artist"], t["title"], t["year"], t["comment"]) == ("Daft Punk", "One More Time", "2001", V)


def test_channel_fallback():
    t = derive_tags({"title": "Cool Track", "channel": "SomeArtistVEVO", "webpage_url": V})
    assert t["artist"] == "SomeArtist" and t["title"] == "Cool Track"


def test_log_handler_keeps_last_n_lines(tmp_path):
    import logging
    from app.main import LastNLinesHandler
    f = tmp_path / "t.log"
    f.write_text("old1\nold2\n")
    h = LastNLinesHandler(f, 5)
    h.setFormatter(logging.Formatter("%(message)s"))
    lg = logging.getLogger("t_handler"); lg.addHandler(h); lg.setLevel(logging.INFO)
    for i in range(10):
        lg.info("line %d\nwrapped", i)
    lines = f.read_text().splitlines()
    assert len(lines) == 5 and lines[-1] == "line 9 | wrapped" and lines[0] == "line 5 | wrapped"
