"""Best-effort lyrics extraction from a video/track description. Returns None if unsure."""
import re

_HEADER = re.compile(r"^\W*(?:full\s+|official\s+)?lyrics?\W*$", re.I)
_BOILER = re.compile(
    r"(https?://|www\.|©|℗|\bfollow\b|subscribe|\bstream(ing)?\b|listen|connect with|credits|"
    r"produced by|written by|available on|spotify|instagram|twitter|facebook|tiktok|"
    r"apple music|booking|business|contact|download|#\w+|@\w+|^\s*\d{1,2}:\d{2})",
    re.I,
)


def _paragraphs(lines):
    para = []
    for ln in lines:
        if ln.strip():
            para.append(ln.strip())
        elif para:
            yield para
            para = []
    if para:
        yield para


def _is_lyric_para(p):
    if any(_BOILER.search(l) for l in p):
        return False
    return sum(len(l) for l in p) / len(p) < 70


def _collect(paras):
    out = []
    for p in paras:
        if not _is_lyric_para(p):
            break
        out.append(p)
    return out


def _render(block):
    return "\n\n".join("\n".join(p) for p in block)


def extract_lyrics(description: str | None) -> str | None:
    if not description:
        return None
    lines = description.replace("\r", "").split("\n")

    # 1) explicit "Lyrics" header line
    for i, ln in enumerate(lines):
        if _HEADER.match(ln):
            block = _collect(_paragraphs(lines[i + 1:]))
            if sum(len(p) for p in block) >= 6:
                return _render(block)

    # 2) headerless: a long, verse-shaped block with repeated lines (chorus)
    paras = list(_paragraphs(lines))
    best, run = [], []
    for p in paras + [["https://end"]]:
        if _is_lyric_para(p):
            run.append(p)
        else:
            if sum(len(x) for x in run) > sum(len(x) for x in best):
                best = run
            run = []
    flat = [l.lower() for p in best for l in p]
    if len(flat) >= 12 and len(set(flat)) < len(flat):
        return _render(best)
    return None
