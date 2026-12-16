import functools
import http.server
import subprocess
import threading

import pytest
from mutagen.id3 import ID3
from mutagen.mp4 import MP4

from app import download, safety


def ff(*a):
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *a], check=True)


@pytest.fixture(scope="module")
def server(tmp_path_factory):
    d = tmp_path_factory.mktemp("srv")
    ff("-f", "lavfi", "-i", "sine=frequency=440:duration=3", "-metadata", "title=Tone", "-metadata", "artist=Tester", str(d / "tone.mp3"))
    ff("-f", "lavfi", "-i", "sine=frequency=330:duration=2", str(d / "voice_memo.wav"))
    ff("-f", "lavfi", "-i", "testsrc=duration=2:size=320x240:rate=15", "-f", "lavfi", "-i", "sine=duration=2",
       "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(d / "clip.mp4"))
    (d / "page.html").write_text("<html>no media here</html>")
    handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(d))
    handler.log_message = lambda *a, **k: None
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture
def private_ok(monkeypatch):
    monkeypatch.setenv("MEDIADL_ALLOW_PRIVATE", "1")


def run(url, fmt, tmp_path):
    return download.run_job(url, fmt, None, tmp_path / "job", lambda *_: None, 600, {})


def test_ssrf_blocked_by_default(server):
    for u in (server + "/tone.mp3", "http://localhost/x", "http://192.168.1.1/", "http://169.254.169.254/", "file:///etc/passwd"):
        with pytest.raises((download.DownloadError, safety.UnsafeURL)):
            download.pick_tool(u)


def test_tool_selection(server, private_ok):
    assert download.pick_tool("https://soundcloud.com/artist/track")["tool"] == "site"
    assert download.pick_tool(server + "/tone.mp3")["tool"] == "direct"
    assert download.pick_tool(server + "/clip.mp4")["tool"] == "direct"


def test_probe_direct_audio_and_video(server, private_ok):
    a = download.probe(server + "/tone.mp3")
    assert (a["kind"], a["title"], a["channel"]) == ("audio", "Tone", "Tester") and a["heights"] == []
    v = download.probe(server + "/clip.mp4")
    assert v["kind"] == "video" and v["heights"] == [240]


def test_direct_mp3_keeps_tags(server, private_ok, tmp_path):
    f = run(server + "/tone.mp3", "mp3", tmp_path)
    t = ID3(f)
    assert f.name == "Tester - Tone.mp3" and str(t["TPE1"]) == "Tester" and "COMM::eng" in t
    assert str(t["COMM::eng"]).startswith(server)


def test_direct_wav_to_mp3_and_filename_title(server, private_ok, tmp_path):
    f = run(server + "/voice_memo.wav", "mp3", tmp_path)
    assert f.suffix == ".mp3" and str(ID3(f)["TIT2"]) == "voice memo"


def test_direct_video_to_mp4_and_mp3(server, private_ok, tmp_path):
    f = run(server + "/clip.mp4", "mp4", tmp_path / "a")
    m = MP4(f)
    assert f.suffix == ".mp4" and "covr" in m  # frame grabbed as cover
    g = run(server + "/clip.mp4", "mp3", tmp_path / "b")
    assert g.suffix == ".mp3" and "APIC:Cover" in ID3(g)


def test_mp4_rejected_for_audio_only(server, private_ok, tmp_path):
    with pytest.raises(download.DownloadError, match="audio-only"):
        run(server + "/tone.mp3", "mp4", tmp_path)


def test_duration_limit(server, private_ok, tmp_path):
    with pytest.raises(download.DownloadError, match="limit"):
        download.run_job(server + "/tone.mp3", "mp3", None, tmp_path / "j", lambda *_: None, 1, {})
