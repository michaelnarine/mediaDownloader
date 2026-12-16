# MediaDownloader

A small self-hosted web app for your home network. Paste a link on your phone, and the server looks it up,
works out whether it's audio or video, converts it to a tagged **MP3** or **MP4**, and gives you a download
link. The file is deleted from the server as soon as the download completes.

> **Intended use:** personal use with content you have the right to download and convert (your own uploads,
> Creative Commons, public domain, or material you're licensed to copy). You are responsible for complying
> with copyright law and the terms of any site you use it with. This project is not affiliated with or
> endorsed by any website or service. It's meant to run on a trusted LAN and **not** to be exposed to the
> internet or offered as a public service.

## Features
- Accepts any `http(s)` link. It picks the right tool automatically:
  - a site supported by [yt-dlp](https://github.com/yt-dlp/yt-dlp) -> yt-dlp
  - a direct audio/video file URL -> plain HTTP download + ffprobe/ffmpeg
  - any other page -> yt-dlp's generic extractor (finds embedded media)
- Detects audio vs. video from the real streams; audio-only sources only offer MP3.
- MP4 quality selector built from the formats actually available.
- Tags written to the output: title, artist, album/year when known, square-cropped cover art, the source link
  as the comment, and lyrics when the description contains something that looks like them.
- Single items only: playlist/collection links are rejected.
- Files are deleted after a completed download, or after 60 minutes if never downloaded.
- Mobile-first page with a progress indicator; no accounts or database.
- Rolling log (last 1000 lines) of requests, files created/deleted, bytes sent, and failures.

## Requirements
- Python 3.10+
- [ffmpeg](https://ffmpeg.org/) (includes `ffprobe`) and [Node.js](https://nodejs.org/) on your `PATH`
  (Node is used by yt-dlp to solve site challenges)

## Run
```sh
./run.sh          # port 8000
./run.sh 8800     # custom port
```
It creates a virtualenv, installs `requirements.txt`, and prints a URL such as `http://192.168.x.x:8800`.
Open that on any device on the same network. On a Raspberry Pi: `sudo apt install ffmpeg nodejs python3-venv`, then run the same script.

Keep yt-dlp current, since sites change often: `.venv/bin/pip install -U yt-dlp`.

## Configuration (environment variables)
| Variable | Default | Meaning |
|---|---|---|
| `MEDIADL_MAX_MINUTES` | `20` | Reject media longer than this |
| `MEDIADL_TTL_MINUTES` | `60` | Delete never-downloaded files after this long |
| `MEDIADL_WORKERS` | `2` | Simultaneous conversions |
| `MEDIADL_LOG_LINES` | `1000` | Lines kept in `logs/mediadownloader.log` |
| `MEDIADL_ALLOW_PRIVATE` | unset | Set to `1` to allow sources on private/LAN addresses |
| `MEDIADL_DOWNLOADS`, `MEDIADL_LOGS` | `./downloads`, `./logs` | Storage locations |

## Security notes
- There is **no authentication**. Only run it on a network you trust.
- Because the server fetches user-supplied links, it refuses private, loopback and link-local addresses by
  default (checked on every redirect) so other devices can't use it to probe your network.
- There is no size cap by default; set limits appropriate for your hardware.

## Tests
```sh
.venv/bin/python -m pytest
```
The tests run offline against a local file server.

## License
GPL-3.0-or-later. See [LICENSE](LICENSE). It depends on [mutagen](https://github.com/quodlibet/mutagen) (GPL-2.0-or-later),
[yt-dlp](https://github.com/yt-dlp/yt-dlp) (Unlicense), FastAPI (MIT), uvicorn and httpx (BSD-3-Clause), and calls
ffmpeg as an external program.
