"""Crossref records of cited papers the library doesn't have (`studyapp crossref`).

The acquisition list (use/acquisitions.py) shows a missing paper by its title,
venue, year and authors rather than by the text of a citing reference. They
come from the Crossref REST API, BATCH DOIs per request
(`/works?filter=doi:a,doi:b`; Crossref ORs repeated filters and leaves out
DOIs it doesn't know), through the Wikipedia client (vocab/wikipedia.py):
throttled, backing off on 429 / 5xx, and never raising. No contact details
are sent: the User-Agent is the generic one.

Every DOI asked is cached in crossref_works, found or not, so it is asked
once; `force` asks again. A request that never got through caches nothing, so
its DOIs are tried on the next run. A DOI containing a comma can't go in a
filter list and is skipped.
"""
from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone

from studyapp.vocab import wikipedia

API_URL = "https://api.crossref.org/works"
BATCH = 20
MIN_INTERVAL = 1.0          # s between requests: well inside Crossref's public-pool limits
FIELDS = "DOI,title,container-title,issued,author,type,is-referenced-by-count"


def client(min_interval: float = MIN_INTERVAL, opener=None) -> wikipedia.Client:
    return wikipedia.Client(min_interval=min_interval, opener=opener, api_url=API_URL)


@dataclass
class Work:
    doi: str
    found: bool
    title: str | None = None
    container: str | None = None
    year: int | None = None
    type: str | None = None
    authors: list[str] = field(default_factory=list)
    cited_by: int | None = None


@dataclass
class LookupResult:
    asked: int = 0              # DOIs sent to Crossref
    found: int = 0
    not_found: int = 0
    failed: int = 0             # in requests that never got through: tried again next run
    skipped: int = 0            # can't be asked (a comma in the DOI)
    requests: int = 0


def _first(values) -> str | None:
    return next((v.strip() for v in values or [] if v and v.strip()), None)


def _author(a: dict) -> str | None:
    if a.get("family"):
        return f"{a['family']}, {a['given']}" if a.get("given") else a["family"]
    return a.get("name")


def parse_item(item: dict) -> Work:
    parts = (item.get("issued") or {}).get("date-parts") or [[None]]
    year = parts[0][0] if parts and parts[0] else None
    return Work(item["DOI"].lower(), True, _first(item.get("title")), _first(item.get("container-title")),
                year if isinstance(year, int) else None, item.get("type"),
                [n for n in (_author(a) for a in item.get("author") or []) if n], item.get("is-referenced-by-count"))


def _store(conn: sqlite3.Connection, works: list[Work]) -> None:
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.executemany(
        "INSERT OR REPLACE INTO crossref_works(doi, found, title, container, year, type, authors, cited_by, fetched_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(w.doi, int(w.found), w.title, w.container, w.year, w.type, json.dumps(w.authors, ensure_ascii=False),
          w.cited_by, now) for w in works])
    conn.commit()


def lookup(conn: sqlite3.Connection, dois: list[str], api: wikipedia.Client, *, force: bool = False,
           progress=None) -> LookupResult:
    """Ask Crossref for every DOI in `dois` not cached yet (all of them with `force`)."""
    result = LookupResult()
    wanted = list(dict.fromkeys(d.lower() for d in dois))
    if not force:
        cached = set(works(conn, wanted))
        wanted = [d for d in wanted if d not in cached]
    askable = [d for d in wanted if "," not in d]
    result.skipped = len(wanted) - len(askable)
    for i in range(0, len(askable), BATCH):
        batch = askable[i:i + BATCH]
        before = api.requests
        rows, failed = _ask(api, batch)
        result.requests += api.requests - before
        result.asked += len(batch)
        result.failed += failed
        result.found += sum(1 for w in rows if w.found)
        result.not_found += sum(1 for w in rows if not w.found)
        _store(conn, rows)
        if progress:
            progress(min(i + BATCH, len(askable)), len(askable))
    return result


def _ask(api: wikipedia.Client, batch: list[str]) -> tuple[list[Work], int]:
    """(records to cache, DOIs that failed). When Crossref refuses a request
    (a 4xx: a DOI its filter can't parse), the DOIs are asked one at a time, so
    one bad DOI doesn't hold back the rest of its batch on every run, and a DOI
    refused on its own is cached as not found (review, 2026-12-13). Anything
    else that fails (offline, 5xx) is tried again on the next run."""
    data = api.get({"filter": ",".join(f"doi:{d}" for d in batch), "rows": str(BATCH), "select": FIELDS})
    items = (data or {}).get("message", {}).get("items") if isinstance(data, dict) else None
    if items is not None:
        got = {w.doi: w for w in (parse_item(it) for it in items if it.get("DOI"))}
        return [got.get(d) or Work(d, False) for d in batch], 0
    refused = api.status is not None and 400 <= api.status < 500 and api.status != 429
    if not refused:
        return [], len(batch)
    if len(batch) == 1:
        return [Work(batch[0], False)], 0
    rows, failed = [], 0
    for d in batch:
        got_rows, got_failed = _ask(api, [d])
        rows += got_rows
        failed += got_failed
    return rows, failed


def works(conn: sqlite3.Connection, dois: list[str]) -> dict[str, Work]:
    """Cached records of `dois` (lowercase), found or not. Empty before the v16 schema:
    read-only commands may open a database no writing command has migrated yet."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'crossref_works'").fetchone():
        return {}
    out: dict[str, Work] = {}
    wanted = [d.lower() for d in dois]
    for i in range(0, len(wanted), 500):
        chunk = wanted[i:i + 500]
        for doi, found, title, container, year, type_, authors, cited_by in conn.execute(
                "SELECT doi, found, title, container, year, type, authors, cited_by FROM crossref_works "
                f"WHERE doi IN ({','.join('?' * len(chunk))})", chunk):
            out[doi] = Work(doi, bool(found), title, container, year, type_, json.loads(authors or "[]"), cited_by)
    return out
