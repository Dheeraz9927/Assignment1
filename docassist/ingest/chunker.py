"""Chunkers. Each chunk is prefixed with the document title so it stays interpretable on its own (helps both
embeddings and citations).

* words (default): fixed word windows of `size` words that advance by `size - overlap`. Paragraph breaks are kept.
* sentences: whole sentences packed up to `size` words; the overlap carries the previous chunk's trailing whole
  sentences (at most `overlap` words). A sentence longer than `size` is cut into word windows."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")


@dataclass
class Chunk:
    ord: int
    text: str
    chunk_hash: str


def title_of(text: str, fallback: str) -> str:
    for line in text.splitlines():
        if line.startswith("# "):
            return line[2:].strip()
    return fallback


def _make(title: str, content: str, out: list[Chunk]) -> None:
    t = f"{title}\n{content}"
    out.append(Chunk(len(out), t, hashlib.sha256(t.encode()).hexdigest()[:24]))


def _sentence_chunks(body: str, title: str, size: int, overlap: int) -> list[Chunk]:
    units: list[tuple[list[str], bool]] = []  # (words of one sentence, ends a line)
    for line in body.splitlines():  # a line break (heading, list item, paragraph) always ends a sentence
        sents = [s.split() for s in _SENTENCE_END.split(line.strip()) if s.strip()]
        for i, w in enumerate(sents):
            while len(w) > size:  # an over-long sentence falls back to word windows
                units.append((w[:size], False))
                w = w[size:]
            units.append((w, i == len(sents) - 1))

    def n_words(us: list[tuple[list[str], bool]]) -> int:
        return sum(len(u[0]) for u in us)

    windows: list[list[tuple[list[str], bool]]] = []
    cur: list[tuple[list[str], bool]] = []
    for u in units:
        if cur and n_words(cur) + len(u[0]) > size:
            windows.append(cur)
            carry: list[tuple[list[str], bool]] = []
            for prev in reversed(cur):  # trailing whole sentences, at most `overlap` words
                if n_words(carry) + len(prev[0]) > overlap:
                    break
                carry.insert(0, prev)
            while carry and n_words(carry) + len(u[0]) > size:
                carry.pop(0)
            cur = carry
        cur.append(u)
    if cur:
        windows.append(cur)
    out: list[Chunk] = []
    for win in windows:
        content = "".join(" ".join(w) + ("\n" if end else " ") for w, end in win).strip()
        if content:
            _make(title, content, out)
    return out


def chunk_text(text: str, title: str, size: int = 120, overlap: int = 25, mode: str = "words") -> list[Chunk]:
    body = "\n".join(line for line in text.splitlines() if not line.startswith("# "))
    if mode == "sentences":
        return _sentence_chunks(body, title, size, overlap)
    if mode != "words":
        raise ValueError(f"unknown chunker {mode!r}: use 'words' or 'sentences'")
    words: list[str] = []
    for para in body.split("\n\n"):
        w = para.split()
        if w:
            words.extend(w + ["\n\n"])
    words = [w for w in words]
    out: list[Chunk] = []
    step = max(1, size - overlap)
    i = 0
    while i < len(words):
        window = words[i : i + size]
        content = " ".join(window).replace(" \n\n ", "\n\n").replace("\n\n", "\n").strip()
        if content:
            t = f"{title}\n{content}"
            out.append(Chunk(len(out), t, hashlib.sha256(t.encode()).hexdigest()[:24]))
        if i + size >= len(words):
            break
        i += step
    return out
