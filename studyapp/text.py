"""The one tokenizer, plus the phrase normalizer used for keyword matching.

tokenize() is a port of V3 src/modules/word_freq.py:24, which is itself a
cleaned-up port of V2's clean_text (src/modules/word_freq.py:130). V2's
banned_word set (line 71) is added to the stopwords (docs/findings.md, "Origins").
"""
from __future__ import annotations

import itertools
import re
import unicodedata
from collections import Counter, defaultdict
from functools import lru_cache

import nltk
from nltk.stem import PorterStemmer

# V3 _EXTRA_STOPWORDS: words beyond NLTK's list that don't discriminate topic,
# plus "et"/"al" from "et al." citations.
_EXTRA_STOPWORDS = frozenset({
    "also", "could", "done", "enough", "far", "get", "got", "gotten", "may",
    "might", "must", "near", "need", "ought", "shall", "since", "theirselves",
    "us", "would", "et", "al",
})

# V2 banned_word (src/modules/word_freq.py:71).
_V2_BANNED_WORDS = frozenset({
    "what", "a", "when", "with", "being", "at", "was", "all", "is",
    "where", "not", "off", "have", "you", "she", "such", "me",
    "enough", "out", "get", "how", "them", "before", "yours", "after",
    "above", "about", "some", "up", "between", "as", "got", "why",
    "are", "far", "will", "down", "own", "yourselves", "his", "their",
    "in", "might", "ought", "i", "were", "he", "must", "below", "to",
    "should", "shall", "did", "nor", "doing", "since", "for", "my",
    "any", "same", "t", "does", "more", "also", "theirselves", "who",
    "herself", "and", "your", "each", "ours", "its", "few", "don",
    "itself", "could", "over", "too", "no", "most", "an", "until",
    "they", "be", "only", "do", "of", "it", "very", "need", "done",
    "would", "may", "from", "her", "near", "theirs", "themselves",
    "we", "through", "gotten", "s", "himself", "ourselves", "just",
    "us", "had", "on", "been", "myself", "yourself", "him", "has",
    "hers", "both", "can", "into", "by", "the", "now", "having", "other",
})

_REPEATED_CHAR_RE = re.compile(r"([a-zA-Z])\1{2,}")
_NON_WORD_RE = re.compile(r"[^\w\s]")
_stemmer = PorterStemmer()


@lru_cache(maxsize=1)
def stop_words() -> frozenset[str]:
    """Loaded lazily so importing studyapp doesn't need the NLTK data."""
    from nltk.corpus import stopwords
    return frozenset(stopwords.words("english")) | _EXTRA_STOPWORDS | _V2_BANNED_WORDS


# What nltk.word_tokenize (Treebank) still splits once punctuation is gone:
# its CONTRACTIONS2 rules. Everything else it does needs punctuation, so on
# this input word_tokenize == str.split() plus these, at ~45x the speed.
_TREEBANK_SPLITS = {
    "cannot": ("can", "not"), "gimme": ("gim", "me"), "gonna": ("gon", "na"),
    "gotta": ("got", "ta"), "lemme": ("lem", "me"), "wanna": ("wan", "na"),
}


@lru_cache(maxsize=1 << 20)
def _stem(token: str) -> str:
    return _stemmer.stem(token)


def tokenize(text: str) -> dict[str, int]:
    """Stem frequencies of `text`: Porter stems of alphabetic, non-stopword
    tokens without a character repeated 3+ times.

    Same output as V3 `tokenize` (nltk.word_tokenize, then filter and stem),
    but counts raw tokens first and filters/stems each distinct token once."""
    counts = Counter(_NON_WORD_RE.sub("", text).lower().split())
    for word, parts in _TREEBANK_SPLITS.items():
        n = counts.pop(word, 0)
        if n:
            for part in parts:
                counts[part] += n
    stops = stop_words()
    freq: dict[str, int] = defaultdict(int)
    for token, n in counts.items():
        if token.isalpha() and token not in stops and not _REPEATED_CHAR_RE.search(token):
            freq[_stem(token)] += n
    return dict(freq)


def tokenize_reference(text: str) -> dict[str, int]:
    """The literal V3 algorithm (nltk.word_tokenize), kept to test tokenize() against."""
    text = _NON_WORD_RE.sub("", text).lower()
    stops = stop_words()
    freq: dict[str, int] = defaultdict(int)
    for token in nltk.word_tokenize(text):
        if token.isalpha() and token not in stops and not _REPEATED_CHAR_RE.search(token):
            freq[_stemmer.stem(token)] += 1
    return dict(freq)


# Hyphen and dash code points that survive NFKC (U+2010..U+2015, minus sign,
# small/fullwidth hyphen-minus are folded to "-" by NFKC already).
_DASH_RE = re.compile(r"[-‐-―−]")
_SPACE_RE = re.compile(r"\s+")


_ALPHA_WORD_RE = re.compile(r"[^\W\d_]{2,}")


def text_status(text: str, min_words: int) -> str:
    """'ok' if `text` has at least `min_words` alphabetic words, else 'empty'
    (a scan whose text layer is page numbers or OCR noise). Stops counting
    at `min_words`, so it is cheap on a long book."""
    n = sum(1 for _ in itertools.islice(_ALPHA_WORD_RE.finditer(text), min_words))
    return "ok" if n >= min_words else "empty"


def normalize_phrase(phrase: str) -> str:
    """Normalize a keyword or label for matching: NFKC, lowercase, hyphens as
    spaces, whitespace collapsed. `PEM-Fuel  Cell` -> `pem fuel cell`."""
    phrase = unicodedata.normalize("NFKC", phrase).lower()
    phrase = _DASH_RE.sub(" ", phrase)
    return _SPACE_RE.sub(" ", phrase).strip()
