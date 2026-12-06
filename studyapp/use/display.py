"""Titles fit to show.

Most article titles are the full title from the PDF's metadata (`studyapp
titles`). The rest are ScienceDirect download names: hyphens for spaces, then
the year and a cut-off journal name, the title itself cut at about 60 characters
(`Hybrid-control-of-a-parallel-platform-based-on-pneumatic-a_2013_Control-Engi`),
shown here as `Hybrid control of a parallel platform based on pneumatic a…`.
"""
from __future__ import annotations

import re

from studyapp.ingest.identity import DOWNLOAD_NAME_RE as _DOWNLOAD_RE
from studyapp.ingest.identity import clean_title

_COPY_RE = re.compile(r"\s*\(\d+\)$")
_DOWNLOAD_TITLE_CHARS = 55     # a title part this long was probably cut by the download name


def display_title(title: str | None, doc_id: str = "") -> str:
    """`Hybrid-control-of-a-parallel-platform-based-on-pneumatic-a_2013_Control-Engi`
    -> `Hybrid control of a parallel platform based on pneumatic a…`. Book titles pass through."""
    if not title:
        return doc_id[:12] or "(untitled)"
    title = clean_title(_COPY_RE.sub("", title.strip()))      # `..._26_09_13_14_06_15 (1)` left by V2's copies
    m = _DOWNLOAD_RE.match(title)
    if not m:
        return title.strip()
    words = m["title"].replace("_", " ").replace("-", " ")
    words = re.sub(r"\s+", " ", words).strip()
    return words + ("…" if len(m["title"]) >= _DOWNLOAD_TITLE_CHARS else "")
