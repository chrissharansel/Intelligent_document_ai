"""Shared text helpers: cleaning, tokenisation, hashing."""
from __future__ import annotations

import hashlib
import re
import unicodedata

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_HYPHEN_BREAK = re.compile(r"(\w)-\n(\w)")
_SPACES = re.compile(r"[ \t ]+")
_NEWLINES = re.compile(r"\n{3,}")
_TOKEN = re.compile(r"[A-Za-z0-9]+(?:[/&][A-Za-z0-9]+)?")

STOPWORDS = frozenset("""
a an and are as at be been but by can could did do does find for from had has have how i if in into is it its
me my of on or our please show tell than that the their them then there these they this to was we were what
when where which who why will with would you your document documents doc docs file files about explain
explaining explains give get any all some
""".split())


def clean_text(text: str) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("﻿", "").replace("​", "")
    text = _CONTROL.sub("", text)
    text = _HYPHEN_BREAK.sub(r"\1\2", text)
    text = _SPACES.sub(" ", text)
    text = "\n".join(line.strip() for line in text.split("\n"))
    return _NEWLINES.sub("\n\n", text).strip()


def stem(token: str) -> str:
    """Very light English stemmer: enough to match plurals and common verb forms."""
    t = token
    if len(t) <= 3 or t.isdigit():
        return t
    for suffix, repl in (("ies", "y"), ("sses", "ss"), ("ing", ""), ("edly", ""), ("ed", ""), ("es", ""),
                         ("s", "")):
        if t.endswith(suffix) and len(t) - len(suffix) >= 3:
            t = t[: -len(suffix)] + repl
            break
    return t


def tokenize(text: str, keep_stopwords: bool = False) -> list[str]:
    """Lower-cased, lightly stemmed word tokens."""
    out = []
    for raw in _TOKEN.findall(text or ""):
        t = raw.lower()
        if not keep_stopwords and t in STOPWORDS:
            continue
        out.append(stem(t))
    return out


def raw_words(text: str) -> list[str]:
    return _TOKEN.findall(text or "")


def normalize_term(text: str) -> str:
    return " ".join(tokenize(text, keep_stopwords=True))


def sha256_text(text: str) -> str:
    return hashlib.sha256(re.sub(r"\s+", " ", text).strip().lower().encode("utf-8")).hexdigest()


def estimate_tokens(text: str) -> int:
    """WordPiece-ish estimate (about 1.3 tokens per word) used when no tokenizer is loaded."""
    return max(1, int(len(raw_words(text)) * 1.3))
