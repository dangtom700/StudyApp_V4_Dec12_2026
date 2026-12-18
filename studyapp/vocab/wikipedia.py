"""Wikipedia as a fallback (docs/architecture.md L2 step 8).

(a) Definitions: the lead paragraph of the page named like an active concept
    that has no mined definition, kept only if it is about the concept's
    subject (cosine with the concept profile >= MIN_LEAD_COS: "Carbon" the
    element is not "carbon" the emissions keyword) and the page isn't a
    disambiguation page. Pages are fetched 20 titles per request, at most two
    requests a second, and cached in wiki_pages by the title asked for, so a
    rebuild never asks twice.

(b) Coverage: V2's 2,025 wiki_topics texts. A topic whose title is a label
    of an active article concept, or whose profile is that concept's
    (cosine >= MERGE_COS), is merged in: its lead paragraph becomes a
    fallback definition. The rest become source='wikipedia' concepts with
    their own profile (the topic text, weighted like the index): they tag
    what the article concepts don't cover (V2's books such as "Syntax of
    Dutch").

The MediaWiki client is a port of V2's throttled `_api_get` (word_freq.py)
onto urllib: backoff on 429 / 5xx, honouring Retry-After (up to MAX_RETRY_AFTER).
A request that never gets through yields None, never an exception: `define`
asks Wikipedia only after its ~16 min page scan, and one dropped connection
must not throw that away.
"""
from __future__ import annotations

import http.client
import json
import re
import sqlite3
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

from studyapp.text import tokenize
from studyapp.use.query import Index
from studyapp.vocab.normalize import label_key
from studyapp.vocab.profiles import Profiles, cosine, weights

API_URL = "https://en.wikipedia.org/w/api.php"
USER_AGENT = "StudyAppV4/0.1 (personal study library tool)"     # generic: no personal details
BATCH = 20                  # TextExtracts' exlimit for intro extracts
MIN_INTERVAL = 0.5
MAX_ATTEMPTS = 4
INITIAL_BACKOFF = 2.0
MAX_RETRY_AFTER = 120.0     # s: a server's Retry-After beyond this is cut down to it, not slept for hours
MIN_LEAD_COS = 0.05         # lead paragraph vs. concept profile
MERGE_COS = 0.8             # topic profile vs. article concept profile
LEAD_MAX_CHARS = 1500
# Some list pages carry no disambiguation flag ("Nitrogen oxide may refer to:").
_REFER_RE = re.compile(r"\bmay (?:also )?refer to\b|\bcan refer to\b|\bis the name of\b", re.I)


def page_url(title: str) -> str:
    return "https://en.wikipedia.org/wiki/" + urllib.parse.quote(title.replace(" ", "_"))


def first_paragraph(extract: str | None) -> str:
    for para in (extract or "").split("\n"):
        para = re.sub(r"\s+", " ", para).strip()
        if len(para.split()) >= 5:
            return para[:LEAD_MAX_CHARS]
    return ""


# --- client ------------------------------------------------------------------

class Client:
    """Throttled JSON API client: MediaWiki by default; Crossref too (corpus/crossref.py)."""

    def __init__(self, user_agent: str = USER_AGENT, min_interval: float = MIN_INTERVAL, opener=None,
                 api_url: str = API_URL):
        self.api_url = api_url
        self.user_agent = user_agent
        self.min_interval = min_interval
        self.opener = opener or urllib.request.urlopen
        self._lock = threading.Lock()
        self._last = 0.0
        self.requests = 0

    def _throttle(self) -> None:
        with self._lock:
            wait = self.min_interval - (time.monotonic() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.monotonic()

    def get(self, params: dict, path: str = "") -> dict | None:
        """The decoded JSON response, or None if it never got through. `status`
        is then the HTTP status that refused it (None: no answer, e.g. offline).
        `path` is appended to the API URL (doi.org takes the DOI in the path)."""
        self.status = None
        url = self.api_url + path + "?" + urllib.parse.urlencode(params)
        backoff = INITIAL_BACKOFF
        for attempt in range(MAX_ATTEMPTS):
            self._throttle()
            self.requests += 1
            try:
                req = urllib.request.Request(url, headers={"User-Agent": self.user_agent})
                with self.opener(req, timeout=30) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                self.status = e.code
                if e.code != 429 and e.code < 500:
                    return None
                retry = e.headers.get("Retry-After") if e.headers else None
                delay = min(float(retry), MAX_RETRY_AFTER) if retry and retry.isdigit() else backoff
            # OSError: URLError, timeouts, and a connection reset while the body
            # is read (which urllib doesn't wrap); HTTPException: IncompleteRead;
            # ValueError: a body that isn't UTF-8 or JSON.
            except (OSError, http.client.HTTPException, ValueError):
                delay = backoff
            if attempt < MAX_ATTEMPTS - 1:
                time.sleep(delay)
                backoff *= 2
        return None


@dataclass
class WikiPage:
    query: str              # lowercased title asked for
    title: str | None       # None: no such page
    pageid: int | None
    revid: int | None
    url: str | None
    extract: str | None
    disambiguation: bool


def fetch(client: Client, titles: list[str]) -> dict[str, WikiPage]:
    """Lead sections of `titles` (redirects followed), keyed by the lowercased title asked for."""
    out: dict[str, WikiPage] = {}
    for i in range(0, len(titles), BATCH):
        batch = titles[i:i + BATCH]
        params = {"action": "query", "format": "json", "formatversion": "2", "redirects": "1",
                  "prop": "extracts|pageprops|info", "exintro": "1", "explaintext": "1", "exlimit": str(BATCH),
                  "ppprop": "disambiguation", "inprop": "url", "titles": "|".join(batch)}
        pages: dict[str, dict] = {}
        renames: dict[str, str] = {}
        cont: dict = {}
        while True:
            data = client.get({**params, **cont})
            if data is None:
                break
            q = data.get("query", {})
            for key in ("normalized", "redirects"):
                for r in q.get(key, []):
                    renames[r["from"]] = r["to"]
            for p in q.get("pages", []):
                merged = pages.setdefault(p["title"], {})
                merged.update({k: v for k, v in p.items() if v is not None})
            if "continue" not in data:
                break
            cont = data["continue"]
        if not pages and data is None:
            continue                                   # network failure: not cached, retried next run
        for t in batch:
            final = t
            for _ in range(3):                         # normalized, then redirected
                final = renames.get(final, final)
            p = pages.get(final)
            key = t.lower()
            if not p or p.get("missing") or p.get("invalid"):
                out[key] = WikiPage(key, None, None, None, None, None, False)
            else:
                out[key] = WikiPage(key, p["title"], p.get("pageid"), p.get("lastrevid"),
                                    p.get("fullurl") or page_url(p["title"]), p.get("extract", ""),
                                    "disambiguation" in (p.get("pageprops") or {}))
    return out


def cached_pages(conn: sqlite3.Connection, titles: list[str], client: Client | None) -> dict[str, WikiPage]:
    """Pages for `titles` from wiki_pages, fetching (and caching) the rest when a client is given."""
    want = sorted({t.lower(): t for t in titles}.items())
    out: dict[str, WikiPage] = {}
    for key, _ in want:
        row = conn.execute("SELECT query, title, pageid, revid, url, extract, disambiguation FROM wiki_pages "
                           "WHERE query = ?", (key,)).fetchone()
        if row:
            out[key] = WikiPage(*row[:6], bool(row[6]))
    todo = [t for key, t in want if key not in out]
    if client and todo:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for i in range(0, len(todo), BATCH * 5):
            got = fetch(client, todo[i:i + BATCH * 5])
            conn.executemany(
                "INSERT INTO wiki_pages VALUES (?,?,?,?,?,?,?,?) ON CONFLICT(query) DO UPDATE SET "
                "title = excluded.title, pageid = excluded.pageid, revid = excluded.revid, url = excluded.url, "
                "extract = excluded.extract, disambiguation = excluded.disambiguation, fetched_at = excluded.fetched_at",
                [(p.query, p.title, p.pageid, p.revid, p.url, p.extract, int(p.disambiguation), now)
                 for p in got.values()])
            conn.commit()
            out.update(got)
    return out


@dataclass
class LeadDefinition:
    concept_id: int
    text: str
    url: str
    revid: int | None
    fetched_at: str | None
    score: float            # cosine with the concept profile


def _usable(p: WikiPage | None) -> bool:
    return bool(p and p.title and not p.disambiguation and first_paragraph(p.extract)
                and not _REFER_RE.search(first_paragraph(p.extract)[:300]))


def _about(query: str, p: WikiPage) -> bool:
    """A page reached by a redirect may be about something else ("sliding mode
    observer" -> Sliding mode control): every stem of the query must occur in it."""
    if label_key(p.title or "") == label_key(query):
        return True
    return set(tokenize(query)) <= set(tokenize(p.extract or ""))


def lead_definitions(conn: sqlite3.Connection, index: Index, profiles: Profiles,
                     concepts: dict[int, list[str]], client: Client | None) -> list[LeadDefinition]:
    """(a): a lead-paragraph definition for each of `concepts` ({id: titles to
    try, in order}) that has a relevant page."""
    chosen: dict[int, tuple[str, WikiPage]] = {}
    depth = max((len(v) for v in concepts.values()), default=0)
    for level in range(depth):                     # first choices for all, then second choices for the rest
        todo = {cid: v[level] for cid, v in concepts.items() if cid not in chosen and len(v) > level}
        pages = cached_pages(conn, list(todo.values()), client)
        for cid, query in todo.items():
            p = pages.get(query.lower())
            if _usable(p) and _about(query, p):
                chosen[cid] = (query, p)
    fetched = dict(conn.execute("SELECT query, fetched_at FROM wiki_pages"))
    out = []
    for cid, (query, p) in chosen.items():
        profile = profiles.as_dict(cid)
        score = cosine(weights(index, p.extract or ""), profile) if profile else 0.0
        if score >= MIN_LEAD_COS:
            out.append(LeadDefinition(cid, first_paragraph(p.extract), p.url or page_url(p.title), p.revid,
                                      fetched.get(p.query), round(score, 4)))
    return out


# --- (b) V2's wiki_topics ------------------------------------------------------

@dataclass
class Topic:
    title: str              # from the file name: 'abnormal psychology'
    lead: str
    url: str
    vec: dict               # weighted like the index
    merged_into: int | None = None
    how: str | None = None  # 'label' | 'profile'
    cos: float = 0.0


def import_topics(conn: sqlite3.Connection, topics_dir: Path) -> int:
    """Copy V2's topic texts (<title>.txt, underscores for spaces) into
    wiki_topics. Additive: a file missing from the folder keeps its row, so
    the folder can be deleted once imported. Returns rows added or changed.
    The caller commits."""
    if not topics_dir.is_dir():
        return 0
    before = conn.total_changes
    for path in sorted(topics_dir.glob("*.txt")):
        conn.execute("INSERT INTO wiki_topics(title, text) VALUES (?, ?) "
                     "ON CONFLICT(title) DO UPDATE SET text = excluded.text WHERE text != excluded.text",
                     (path.stem.replace("_", " ").strip(), path.read_text(encoding="utf-8", errors="replace")))
    return conn.total_changes - before


def topics_digest(conn: sqlite3.Connection) -> str:
    """Changes whenever a topic is added, removed or edited: part of `define`'s fingerprint."""
    import hashlib
    h = hashlib.sha256()
    for title, text in conn.execute("SELECT title, text FROM wiki_topics ORDER BY title"):
        h.update(f"{title}\t{hashlib.sha256(text.encode()).hexdigest()}\n".encode())
    return h.hexdigest()[:16]


def load_topics(conn: sqlite3.Connection, index: Index) -> list[Topic]:
    return [Topic(title, first_paragraph(text), page_url(title), weights(index, text))
            for title, text in conn.execute("SELECT title, text FROM wiki_topics ORDER BY title")]


def match_topics(topics: list[Topic], profiles: Profiles, labels: dict[str, int]) -> None:
    """Set merged_into on topics that are an article concept already: by label, else by profile."""
    m = profiles.matrix
    for t in topics:
        cid = labels.get(label_key(t.title))
        if cid is not None:
            t.merged_into, t.how = cid, "label"
            continue
        if not t.vec or m.shape[0] == 0:
            continue
        cols = np.fromiter(t.vec.keys(), dtype=np.int64, count=len(t.vec))
        vals = np.fromiter(t.vec.values(), dtype=np.float64, count=len(t.vec))
        sims = m[:, cols] @ vals
        best = int(np.argmax(sims))
        if sims[best] >= MERGE_COS:
            t.merged_into, t.how, t.cos = profiles.concept_ids[best], "profile", round(float(sims[best]), 4)
