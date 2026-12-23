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

Retractions (prep/retraction.py): Crossref lists a retraction, withdrawal or
removal notice in a work's `updated-by` (the retracted paper; sources: the
publisher and Retraction Watch) or `update-to` (the notice itself). Every
record fetched here also fills retraction_checks, and `check_retractions` asks
for just that (and the title) for DOIs of the library and of incoming files.

The DOI registry: a DOI Crossref doesn't know is asked once of doi.org's
handle API (`check_registry`, cached in doi_registry). A DOI cut short when a
reference list was read (`10.1007/978-3`, `10.3390/ijerph1`) exists nowhere
and pools the citations of many different works, so it ranked high on the
acquisition list; one registered elsewhere (DataCite: arXiv, EU reports, data
sets) is a real work and stays.
"""
from __future__ import annotations

import html
import json
import re
import sqlite3
import urllib.parse
from dataclasses import dataclass, field
from datetime import datetime, timezone

from studyapp.vocab import wikipedia

API_URL = "https://api.crossref.org/works"
REGISTRY_URL = "https://doi.org/api/handles/"
REGISTRY_INTERVAL = 0.5     # s between doi.org requests (one DOI each)
BATCH = 20
MIN_INTERVAL = 1.0          # s between requests: well inside Crossref's public-pool limits
FIELDS = "DOI,title,subtitle,container-title,issued,author,type,is-referenced-by-count,updated-by,update-to"
RETRACTION_FIELDS = "DOI,title,updated-by,update-to"
RETRACTION_TYPES = frozenset({"retraction", "withdrawal", "removal"})   # not corrections, errata, concerns
SERIAL_TYPES = frozenset({"journal", "book-series", "proceedings-series", "report-series"})   # containers, not works
# Real DOIs that reference managers stamp onto unrelated references, so their citer count
# is noise. 10.1017/cbo9781107415324.004 (IPCC 2013, WG1 Summary for Policymakers): 34
# citers on 2026-12-23, none of whose references names it (most were stamped "J. Chem. Inf.
# Model. 53(9), 1689-1699", a catalogue error). Found by hand: comparing a work's title with
# its citing references flagged nine more, all genuine (glued words, cut author lists).
GHOST_DOIS = frozenset({"10.1017/cbo9781107415324.004"})


def client(min_interval: float = MIN_INTERVAL, opener=None) -> wikipedia.Client:
    return wikipedia.Client(min_interval=min_interval, opener=opener, api_url=API_URL)


def registry_client(min_interval: float = REGISTRY_INTERVAL, opener=None) -> wikipedia.Client:
    return wikipedia.Client(min_interval=min_interval, opener=opener, api_url=REGISTRY_URL)


@dataclass
class Retraction:
    type: str                   # retraction | withdrawal | removal
    notice_doi: str | None
    source: str | None          # publisher | retraction-watch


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
    retraction: Retraction | None = None
    subtitle: str | None = None     # '' when it has none; None: never asked for (cached before v22)


@dataclass
class Check:
    """A DOI's cached retraction status (retraction_checks)."""
    doi: str
    retracted: bool
    type: str | None
    notice_doi: str | None
    source: str | None
    title: str | None
    checked_at: str


@dataclass
class LookupResult:
    asked: int = 0              # DOIs sent to Crossref
    found: int = 0
    not_found: int = 0
    failed: int = 0             # in requests that never got through: tried again next run
    skipped: int = 0            # can't be asked (a comma in the DOI)
    requests: int = 0


# Ti<sub>3</sub>AlC is one word: Crossref's layout white space (it holds a line break) round
# a sub/superscript goes; a plain space ("CO<sub>2</sub> capture") stays
_INLINE_TAG_RE = re.compile(r"(?:[ \t]*\n\s*)?</?(?:sub|sup)\b[^>]*>(?:[ \t]*\n\s*)?", re.I)
_BREAK_RE = re.compile(r"\s*<br\s*/?>\s*", re.I)
_TAG_RE = re.compile(r"<[^>]*>")
_SPACE_RE = re.compile(r"\s+")


def clean(text: str | None) -> str | None:
    """Crossref text as plain text: entities decoded (some escaped twice: `&amp;lt;BR&amp;gt;`),
    JATS / HTML tags dropped (a line break becomes '; '), runs of white space one space."""
    if not text:
        return text
    for _ in range(3):                      # until no entity is left
        decoded = html.unescape(text)
        if decoded == text:
            break
        text = decoded
    text = _TAG_RE.sub("", _BREAK_RE.sub("; ", _INLINE_TAG_RE.sub("", text)))
    return _SPACE_RE.sub(" ", text).strip() or None


def _first(values) -> str | None:
    return next((c for c in (clean(v) for v in values or []) if c), None)


def _author(a: dict) -> str | None:
    if a.get("family"):
        return f"{a['family']}, {a['given']}" if a.get("given") else a["family"]
    return a.get("name")


def _retraction(item: dict) -> Retraction | None:
    """The first retraction-type update of the work (`updated-by`: it was retracted)
    or that the work is (`update-to`: it is the notice). Elsevier lists the paper's own
    DOI as the notice, other publishers a separate notice DOI."""
    own = (item.get("DOI") or "").lower() or None
    for key in ("updated-by", "update-to"):
        for u in item.get(key) or []:
            kind = (u.get("type") or "").lower()
            if kind in RETRACTION_TYPES:
                notice = (u.get("DOI") or "").lower() or None if key == "updated-by" else own
                return Retraction(kind, notice, u.get("source"))
    return None


def parse_item(item: dict) -> Work:
    parts = (item.get("issued") or {}).get("date-parts") or [[None]]
    year = parts[0][0] if parts and parts[0] else None
    return Work(item["DOI"].lower(), True, _first(item.get("title")), _first(item.get("container-title")),
                year if isinstance(year, int) else None, item.get("type"),
                [n for n in (_author(a) for a in item.get("author") or []) if n], item.get("is-referenced-by-count"),
                _retraction(item), _first(item.get("subtitle")) or "")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _store_checks(conn: sqlite3.Connection, works: list[Work], now: str) -> None:
    conn.executemany(
        "INSERT OR REPLACE INTO retraction_checks(doi, retracted, type, notice_doi, source, title, checked_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        [(w.doi, int(w.retraction is not None), *((w.retraction.type, w.retraction.notice_doi, w.retraction.source)
                                                   if w.retraction else (None, None, None)), w.title, now)
         for w in works])


def _store(conn: sqlite3.Connection, works: list[Work]) -> None:
    now = _now()
    conn.executemany(
        "INSERT OR REPLACE INTO crossref_works(doi, found, title, subtitle, container, year, type, authors, cited_by, "
        "fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(w.doi, int(w.found), w.title, w.subtitle if w.found else None, w.container, w.year, w.type,
          json.dumps(w.authors, ensure_ascii=False), w.cited_by, now) for w in works])
    _store_checks(conn, works, now)
    conn.commit()


def _store_checks_only(conn: sqlite3.Connection, works: list[Work]) -> None:
    _store_checks(conn, works, _now())
    conn.commit()


def lookup(conn: sqlite3.Connection, dois: list[str], api: wikipedia.Client, *, force: bool = False,
           progress=None) -> LookupResult:
    """Ask Crossref for every DOI in `dois` not cached yet (all of them with `force`), and
    once more for a record cached before subtitles were asked for (v22)."""
    wanted = list(dict.fromkeys(d.lower() for d in dois))
    if not force:
        cached = works(conn, wanted)
        wanted = [d for d in wanted if d not in cached or (cached[d].found and cached[d].subtitle is None)]
    return _run(conn, wanted, api, FIELDS, _store, progress)


def check_retractions(conn: sqlite3.Connection, dois: list[str], api: wikipedia.Client,
                      progress=None) -> LookupResult:
    """Ask Crossref whether each DOI in `dois` was retracted (all of them: the caller
    picks which are due) and cache the answers in retraction_checks."""
    return _run(conn, list(dict.fromkeys(d.lower() for d in dois)), api, RETRACTION_FIELDS,
                _store_checks_only, progress)


def _run(conn, wanted: list[str], api: wikipedia.Client, select: str, store, progress) -> LookupResult:
    result = LookupResult()
    askable = [d for d in wanted if "," not in d]
    result.skipped = len(wanted) - len(askable)
    for i in range(0, len(askable), BATCH):
        batch = askable[i:i + BATCH]
        before = api.requests
        rows, failed = _ask(api, batch, select)
        result.requests += api.requests - before
        result.asked += len(batch)
        result.failed += failed
        result.found += sum(1 for w in rows if w.found)
        result.not_found += sum(1 for w in rows if not w.found)
        store(conn, rows)
        if progress:
            progress(min(i + BATCH, len(askable)), len(askable))
    return result


def _ask(api: wikipedia.Client, batch: list[str], select: str = FIELDS) -> tuple[list[Work], int]:
    """(records to cache, DOIs that failed). When Crossref refuses a request
    (a 4xx: a DOI its filter can't parse), the DOIs are asked one at a time, so
    one bad DOI doesn't hold back the rest of its batch on every run, and a DOI
    refused on its own is cached as not found (review, 2026-12-13). Anything
    else that fails (offline, 5xx) is tried again on the next run."""
    data = api.get({"filter": ",".join(f"doi:{d}" for d in batch), "rows": str(BATCH), "select": select})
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
        got_rows, got_failed = _ask(api, [d], select)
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
        for doi, found, title, container, year, type_, authors, cited_by, subtitle in conn.execute(
                "SELECT doi, found, title, container, year, type, authors, cited_by, subtitle FROM crossref_works "
                f"WHERE doi IN ({','.join('?' * len(chunk))})", chunk):
            out[doi] = Work(doi, bool(found), clean(title), clean(container), year, type_,   # cached raw before
                            json.loads(authors or "[]"), cited_by, subtitle=clean(subtitle))
    return out


def _has(conn: sqlite3.Connection, table: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE name = ?", (table,)).fetchone() is not None


def checks(conn: sqlite3.Connection, dois: list[str] | None = None) -> dict[str, Check]:
    """Cached retraction status of `dois` (lowercase), or of every DOI asked. Empty
    before the v19 schema (read-only commands may open an older database)."""
    if not _has(conn, "retraction_checks"):
        return {}
    sql = "SELECT doi, retracted, type, notice_doi, source, title, checked_at FROM retraction_checks"
    if dois is None:
        return {r[0]: Check(r[0], bool(r[1]), *r[2:]) for r in conn.execute(sql)}
    out: dict[str, Check] = {}
    wanted = [d.lower() for d in dois]
    for i in range(0, len(wanted), 500):
        chunk = wanted[i:i + 500]
        for r in conn.execute(f"{sql} WHERE doi IN ({','.join('?' * len(chunk))})", chunk):
            out[r[0]] = Check(r[0], bool(r[1]), *r[2:])
    return out


def registry_due(conn: sqlite3.Connection, dois: list[str]) -> list[str]:
    """Those of `dois` (lowercase) that Crossref answered "not found" and doi.org wasn't asked about."""
    cached = works(conn, dois)
    unknown = [d for d in dict.fromkeys(x.lower() for x in dois) if d in cached and not cached[d].found]
    if not unknown or not _has(conn, "doi_registry"):
        return unknown
    asked: set[str] = set()
    for i in range(0, len(unknown), 500):
        chunk = unknown[i:i + 500]
        asked |= {d for (d,) in conn.execute(
            f"SELECT doi FROM doi_registry WHERE doi IN ({','.join('?' * len(chunk))})", chunk)}
    return [d for d in unknown if d not in asked]


def check_registry(conn: sqlite3.Connection, dois: list[str], api: wikipedia.Client,
                   progress=None) -> LookupResult:
    """Ask doi.org whether each of `dois` exists and cache the answers. The handle
    API's responseCode: 1 found, 200 found but without a URL value (still registered),
    100 not found (also a 404). Anything else (offline, 5xx, 429 after the retries)
    caches nothing: tried again on the next run."""
    result = LookupResult()
    wanted = list(dict.fromkeys(d.lower() for d in dois))
    for i, doi in enumerate(wanted, 1):
        before = api.requests
        data = api.get({"type": "URL"}, path=urllib.parse.quote(doi, safe="/"))
        result.requests += api.requests - before
        result.asked += 1
        if isinstance(data, dict) and data.get("responseCode") in (1, 100, 200):
            registered = data["responseCode"] != 100
        elif data is None and api.status == 404:
            registered = False
        else:
            result.failed += 1
            continue
        result.found += registered
        result.not_found += not registered
        conn.execute("INSERT OR REPLACE INTO doi_registry(doi, registered, checked_at) VALUES (?, ?, ?)",
                     (doi, int(registered), _now()))
        conn.commit()
        if progress:
            progress(i, len(wanted))
    return result


def unregistered_dois(conn: sqlite3.Connection) -> set[str]:
    """Cited DOIs that exist nowhere (doi.org doesn't know them): cut short when read.
    Empty before the v20 schema."""
    if not _has(conn, "doi_registry"):
        return set()
    return {d for (d,) in conn.execute("SELECT doi FROM doi_registry WHERE registered = 0")}


def serial_dois(conn: sqlite3.Connection) -> set[str]:
    """Cited DOIs of a whole journal or series (`10.1002/14651858`, the Cochrane Database):
    a paper's DOI cut back to its journal's, pooling many papers. doi.org knows them, so
    the registry check keeps them."""
    if not _has(conn, "crossref_works"):
        return set()
    return {d for (d,) in conn.execute(
        f"SELECT doi FROM crossref_works WHERE found = 1 AND type IN ({','.join('?' * len(SERIAL_TYPES))})",
        sorted(SERIAL_TYPES))}


def retracted_dois(conn: sqlite3.Connection) -> set[str]:
    """DOIs known to be retracted: flagged by Crossref, or a cached record whose
    title carries the publisher's RETRACTED stamp (cached before v19 and not
    checked yet)."""
    out: set[str] = set()
    if _has(conn, "retraction_checks"):
        out |= {d for (d,) in conn.execute("SELECT doi FROM retraction_checks WHERE retracted = 1")}
    if _has(conn, "crossref_works"):
        out |= {d for (d,) in conn.execute(
            "SELECT doi FROM crossref_works WHERE found = 1 AND (title LIKE 'RETRACTED%' OR title LIKE 'WITHDRAWN%')")}
    return out
