"""`studyapp` console script.

    studyapp add articles|books        new downloads end to end:
        retracted -> dedupe -> compress -> hash -> ingest -> enrich -> vectors   (each also runs alone)
    studyapp retracted         remove retracted papers from the library; delete retracted downloads
    studyapp ingest articles   extract ../articles/*.pdf page by page
    studyapp ingest books      extract book PDFs (books/, then BOOK_ARCHIVE_DIR) page by page
    studyapp vectors           tokenize new/changed documents, rebuild the TF-IDF index
    studyapp enrich            article metadata (journal, year, abstract, keywords) + citations
    studyapp vocab             M1 concepts from article keywords
    studyapp profiles          M2 concept profiles + Wikipedia concepts (~3 min; all `tag` needs)
    studyapp define            M2 mined definitions + Wikipedia leads (~25 min; runs profiles first)
    studyapp tag               M3 concept tags per chunk and document
    studyapp related           M4 recommendation candidates per document, stored (~5 min)
    studyapp query [FILE]      rank books and articles against a prompt (default: examples/PROMPT.txt)
    studyapp cite HASH         what a document cites, and what cites it, in the library
    studyapp missing           papers the library cites most but doesn't have
    studyapp search WORDS      full-text search (after `studyapp fts`), best page per document
    studyapp recommend HASH    documents to read next, with the reasons (from `related`)
    studyapp export            Obsidian vault: concept, book and article notes
    studyapp prompts           reading lists for the prompts in the vault (notes/prompts/prompts), tuned by your ticks
    studyapp import-legacy     copy what V4 still reads from legacy/ into the database (once)
    studyapp stats             corpus counts
"""
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

from studyapp import config, db
from studyapp.config import REPO_DIR, load_paths
from studyapp.corpus.stats import corpus_counts
from studyapp.corpus.vectors import build_index, index_dir, update_terms
from studyapp.ingest.pdf import ingest_pdfs


def _print_counts(conn) -> None:
    for key, value in corpus_counts(conn).items():
        print(f"  {key:<18} {value:>10,}")


def _every(show):
    """A progress callback for a stage, which reports every item or batch: calls show(done, total)
    each time another config.PROGRESS_EVERY are done, and at the end."""
    every, last = config.PROGRESS_EVERY, 0

    def progress(done: int, total: int) -> None:
        nonlocal last
        if done < last:             # the same callback, on its next stage
            last = 0
        due = done // every > last // every or done == total
        last = done
        if due:
            show(done, total)
    return progress


def _counter(unit: str, prefix: str = ""):
    """Progress on one line, rewritten in place."""
    return _every(lambda done, total: print(f"\r  {prefix}{done:,}/{total:,} {unit}".rstrip(), end="", flush=True))


def _ingest_pdfs(conn, paths, args, corpus: str, folders: list) -> None:
    print(f"extracting: {', '.join(str(f) for f in folders)}  (batch {args.batch}, jobs {args.jobs or 'auto'})")
    r = ingest_pdfs(conn, paths, folders, corpus, force=args.force, jobs=args.jobs,
                    batch=args.batch, limit=args.limit, progress=_counter("documents"))
    print(f"\n{r.seen:,} PDFs: extracted {r.extracted:,}, unchanged {r.unchanged:,}, "
          f"already extracted from the other library {r.in_other_corpus:,}, failed {len(r.failed):,}")
    for doc_id, error in r.failed[:20]:
        print(f"  failed  {doc_id}  {error}")
    if r.hash_mismatch:
        print(f"{len(r.hash_mismatch):,} file(s) whose bytes no longer hash to their name "
              f"(changed after renaming), e.g. {r.hash_mismatch[0]}")
    if r.not_hash_named:
        print(f"{len(r.not_hash_named):,} PDF(s) not named <sha256>.pdf were skipped, e.g. {r.not_hash_named[0]}")
    if r.papers_in_books:
        print(f"{r.papers_in_books:,} short paper(s) with a DOI in the books folder: now articles")
    if r.refused_retracted:
        print(f"{r.refused_retracted:,} PDF(s) kept out as retracted were skipped (their file could not be deleted)")


def _ingest_articles(conn, paths, args) -> None:
    _ingest_pdfs(conn, paths, args, "articles", [paths.articles_dir])


def _ingest_books(conn, paths, args) -> None:
    archive = paths.book_archive_dir
    if archive is not None and not archive.is_dir():
        raise SystemExit(f"book archive {archive} not found -- is the external drive connected?")
    _ingest_pdfs(conn, paths, args, "books", [paths.books_dir, *([archive] if archive else [])])


def cmd_ingest(args) -> int:
    paths = load_paths()
    print(f"root: {paths.root}\ndb:   {paths.db}")
    conn = db.connect(paths.db)
    try:
        {"articles": _ingest_articles, "books": _ingest_books}[args.source](conn, paths, args)
        _print_counts(conn)
    finally:
        conn.close()
    return 0


def cmd_vectors(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        print("tokenizing documents whose text changed...")
        updated, unchanged = update_terms(conn, jobs=args.jobs, progress=_counter("documents"))
        print(f"\n  tokenized {updated:,}, unchanged {unchanged:,}")
        info = build_index(conn, index_dir(paths.db), force=args.force)
        if info.skipped:
            print("index is current: nothing to rebuild")
        else:
            print(f"index: {info.n_docs:,} documents x {info.n_stems:,} stems, "
                  f"{info.nnz:,} nonzeros -> {index_dir(paths.db)}")
    finally:
        conn.close()
    return 0


KIND_TAG = {"book": "Book", "article": "Article"}


def cmd_query(args) -> int:
    from studyapp.use.query import load_index, rank, read_prompt, unindexed_count

    paths = load_paths()
    prompt_path = args.prompt_file
    if not prompt_path.is_file():
        raise SystemExit(f"prompt file not found: {prompt_path}")
    text = read_prompt(prompt_path)
    if not text:
        raise SystemExit(f"prompt is empty -- write your query in {prompt_path}")
    directory = index_dir(paths.db)
    if not (directory / "doc_tfidf.npz").is_file():
        raise SystemExit("no index yet -- run `studyapp vectors` first")

    index = load_index(directory)
    conn = db.connect(paths.db)
    try:
        result = rank(index, conn, text, top=None if args.all else args.top, kind=args.kind,
                      year_from=args.year_from, year_to=args.year_to, journal=args.journal,
                      passages=0 if args.no_passages else 20)
        missing = unindexed_count(conn, index)
    finally:
        conn.close()

    print(f"Prompt: {prompt_path.name} ({len(text.split()):,} words, {result.n_terms} terms"
          + (f"; not in the index: {', '.join(result.ignored[:8])}{' ...' if len(result.ignored) > 8 else ''}"
             if result.ignored else "") + ")")
    if missing:
        print(f"note: {missing:,} document(s) ingested since the last `studyapp vectors` are not searched")
    if not result.hits:
        print("No matching documents.")
        return 0
    print(f"{result.n_matching:,} matching documents, showing {len(result.hits):,}\n")
    indent = " " * 23
    print(f"{'Rank':>4}  {'Score':>6}  {'Kind':<7}  File hash / Name")
    print(f"{'-' * 4}  {'-' * 6}  {'-' * 7}  {'-' * 68}")
    for h in result.hits:
        print(f"{h.rank:>4}  {h.score:>6.4f}  {KIND_TAG.get(h.kind, h.kind):<7}  {h.doc_id}")
        print(f"{indent}{h.title or '(no recorded name)'}")
        about = [str(x) for x in (h.journal, h.year) if x]
        if h.cited_by:
            about.append(f"cited by {h.cited_by} of your documents")
        if about:
            print(f"{indent}{' · '.join(about)}")
        if h.passage is not None:
            ps = h.passage
            where = f"p. {ps.page}" if ps.page is not None else f"part {ps.chunk_seq + 1}"
            print(f"{indent}{where}: \u201c{ps.snippet}\u201d")
        if args.explain:
            print(f"{indent}matched on: {', '.join(h.terms)}")
    return 0


def _run_enrich(conn, args) -> None:
    from studyapp.corpus.citations import enrich_citations
    from studyapp.ingest.article_meta import enrich_meta

    force = getattr(args, "force", False)
    m = enrich_meta(conn, force=force, progress=_counter("documents"))
    print(f"\n  metadata: parsed {m.parsed:,} article(s), unchanged {m.unchanged:,}; "
          f"journal {m.with_journal:,}, keywords {m.with_keywords:,}, abstract {m.with_abstract:,}")
    c = enrich_citations(conn, force=force, progress=_counter("documents"))
    print(f"\n  citations: parsed {c.parsed:,} document(s), unchanged {c.unchanged:,}; {c.citations:,} DOIs cited")


def cmd_enrich(args) -> int:
    conn = db.connect(load_paths().db)
    try:
        _run_enrich(conn, args)
    finally:
        conn.close()
    return 0


def cmd_vocab(args) -> int:
    from studyapp.vocab.build import build_vocab, find_concept

    conn = db.connect(load_paths().db)
    try:
        if not conn.execute("SELECT 1 FROM doc_keywords LIMIT 1").fetchone():
            raise SystemExit("no author keywords yet -- run `studyapp enrich` first")
        print("reading acronym definitions in the articles...")
        r = build_vocab(conn, force=args.force, progress=_counter("documents"))
        if r.skipped:
            print("keywords and article text unchanged since the last build: nothing to do (--force to rebuild)")
        else:
            print(f"\n{r.keyword_uses:,} keyword uses -> {r.concepts:,} concepts, {r.active:,} active "
                  f"(in >= 3 articles); {r.labels:,} labels; {r.broader:,} broader and {r.related:,} related links; "
                  f"{r.acronym_pairs:,} acronym definitions; {r.reused_ids:,} concept ids kept from the last build")
        # M1 acceptance checks (docs/architecture.md).
        short = conn.execute("SELECT count(*) FROM concept_labels WHERE length(label) <= 2").fetchone()[0]
        variants = ["pem fuel cell", "pemfc", "proton exchange membrane fuel cell",
                    "polymer electrolyte membrane fuel cell", "PEM fuel cells"]
        ids = {v: find_concept(conn, v) for v in variants}
        one = len({i for i in ids.values()}) == 1 and None not in ids.values()
        fc = find_concept(conn, "fuel cell")
        print(f"check: labels of <= 2 chars: {short}")
        print(f"check: PEMFC variants in one concept: {'yes' if one else 'NO ' + str(ids)}; "
              f"'fuel cell' separate: {'yes' if fc and fc not in ids.values() else 'NO'}")
    finally:
        conn.close()
    return 0


def _m2_inputs(paths):
    directory = index_dir(paths.db)
    if not (directory / "doc_tfidf.npz").exists():
        raise SystemExit("no index yet -- run `studyapp vectors` first")
    conn = db.connect(paths.db)
    if not conn.execute("SELECT 1 FROM concepts WHERE source = 'article' LIMIT 1").fetchone():
        conn.close()
        raise SystemExit("no concepts yet -- run `studyapp vocab` first")
    return conn, directory


def _print_profiles(r) -> None:
    if r.skipped:
        print("profiles: vocabulary, index and topics unchanged: current")
        return
    print(f"profiles: {r.concepts:,} article concepts; wiki_topics: {r.topics:,} -> {r.topics_by_label:,} merged "
          f"by label, {r.topics_by_profile:,} by profile, {r.wiki_concepts:,} kept as Wikipedia concepts")


def cmd_profiles(args) -> int:
    from studyapp.vocab.define import build_concept_profiles

    conn, directory = _m2_inputs(load_paths())
    try:
        _print_profiles(build_concept_profiles(conn, directory, force=args.force, log=lambda *a: None))
    finally:
        conn.close()
    return 0


def cmd_define(args) -> int:
    from studyapp.vocab.define import build_definitions

    paths = load_paths()
    conn, directory = _m2_inputs(paths)
    try:
        r = build_definitions(conn, paths.db, directory, wiki=not args.offline, force=args.force, jobs=args.jobs,
                              progress=_counter("documents"), log=lambda *a: None)
    finally:
        conn.close()
    _print_profiles(r.profiles)
    if r.skipped:
        print("definitions: profiles unchanged since the last run: nothing to do (--force to redo)")
        return 0
    pct = lambda n: f"{n:,}/{r.active:,} ({100 * n / max(r.active, 1):.1f}%)"  # noqa: E731
    print(f"\n{r.candidates:,} candidate sentences -> {r.mined:,} mined definitions")
    print(f"active concepts with a mined definition: {pct(r.mined_concepts)}")
    print(f"... with any definition (Wikipedia lead as fallback): {pct(r.defined)}"
          + (f"; {r.requests} Wikipedia requests" if r.requests else ""))
    return 0


def cmd_concept(args) -> int:
    from studyapp.use.concepts import concept_documents
    from studyapp.use.display import display_title
    from studyapp.vocab.build import concept_view, find_concept
    from studyapp.vocab.define import definitions_of

    conn = db.connect(load_paths().db)
    try:
        cid = find_concept(conn, args.label)
        if cid is None:
            raise SystemExit(f"no concept has the label {args.label!r} -- run `studyapp vocab` first?")
        v = concept_view(conn, cid)
        defs = definitions_of(conn, cid)
        books = concept_documents(conn, cid, "book", args.show)
        articles = concept_documents(conn, cid, "article", args.show)
        n_books, n_articles = conn.execute(
            "SELECT count(DISTINCT CASE WHEN d.kind = 'book' THEN t.doc_id END), "
            "count(DISTINCT CASE WHEN d.kind = 'article' THEN t.doc_id END) "
            "FROM doc_concepts t JOIN documents d USING (doc_id) WHERE t.concept_id = ?", (cid,)).fetchone()
    finally:
        conn.close()
    print(f"[{v.concept_id}] {v.pref}  ({v.status}, author keyword of {v.support:,} article(s))")
    for d in defs:
        if d.source_kind == "mined":
            where = f"{d.doc_id[:12]} p.{d.page_no}  {(d.title or '')[:60]}"
        else:
            where = d.url or d.source_kind
        print(f"  {'definition' if d.is_primary else '      also'}: {d.text}\n{'':16}-- {d.source_kind}, {where}")
    print("  labels:  " + "; ".join(f"{label} ({kind}, {freq})" for label, kind, freq in v.labels))
    for heading, items in (("broader", v.broader), ("narrower", v.narrower[: args.show])):
        if items:
            print(f"  {heading}: " + "; ".join(name for _, name in items))
    if v.related:
        print("  related: " + "; ".join(f"{name} ({w:.1f})" for _, name, w in v.related))
    for heading, listed, n in (("books", books, n_books), ("articles", articles, n_articles)):
        if not listed:
            continue
        print(f"  {heading} ({len(listed)} of {n:,}):")
        for x in listed:
            notes = [f"p.{x.first_page}"] if x.first_page else []
            notes += ["author keyword"] if x.origin == "author" else []
            notes += ["via narrower"] if x.via_narrower else []
            notes += ["accepted"] if x.origin == "owner" else []
            print(f"    {x.doc_id[:12]}  {display_title(x.title, x.doc_id)[:70]:<70}  {', '.join(notes)}")
    return 0


def _print_article_titles(r, dry_run: bool, show: int) -> None:
    verb = "would complete" if dry_run else "completed"
    print(f"articles with a cut download name: {verb} {len(r.completed):,} from PDF metadata; "
          f"{r.no_metadata:,} have no metadata title, {len(r.disagree):,} disagree (names kept); "
          f"{r.unchanged:,} unchanged")
    if r.missing_pdf:
        print(f"  {r.missing_pdf:,} article PDFs not found in the articles folder: skipped, titles left as they are")
    for _, name, title in r.completed[:show]:
        print(f"  {name[:45]:<45} -> {title[:90]}")
    for doc_id, name, meta in r.disagree[:show]:
        print(f"  [disagrees] {doc_id[:12]}  {name[:40]}  vs  {meta[:60]}")


def cmd_titles(args) -> int:
    from studyapp.ingest.titles import fill_article_titles, fill_missing_titles

    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        a = fill_article_titles(conn, paths, force=args.force, dry_run=args.dry_run,
                                progress=_every(lambda i, n: print(f"  {i:,}/{n:,} articles", flush=True)))
        r = fill_missing_titles(conn, paths, dry_run=args.dry_run)
    finally:
        conn.close()
    _print_article_titles(a, args.dry_run, args.show)
    by_source: dict[str, int] = {}
    for _, source, _ in r.filled:
        by_source[source] = by_source.get(source, 0) + 1
    verb = "would fill" if args.dry_run else "filled"
    print(f"documents without a recorded name: {verb} {len(r.filled):,} "
          f"({', '.join(f'{n:,} from {s}' for s, n in sorted(by_source.items())) or 'none'}), "
          f"unresolved {len(r.unresolved):,}")
    for doc_id, source, title in r.filled[: args.show]:
        print(f"  [{source:<12}] {doc_id[:12]}  {title[:90]}")
    for doc_id in r.unresolved:
        print(f"  [unresolved  ] {doc_id}")
    return 0


def _resolve_doc(conn, ref: str) -> str:
    """A full hash, a unique hash prefix (>= 6 chars), or a DOI."""
    ref = ref.strip().lower().removesuffix(".pdf")
    if ref.startswith("10."):
        row = conn.execute("SELECT doc_id FROM documents WHERE lower(doi) = ? ORDER BY doc_id", (ref,)).fetchone()
        if row:
            return row[0]
        raise SystemExit(f"no document with DOI {ref}")
    if len(ref) < 6:
        raise SystemExit("give at least 6 characters of the hash")
    rows = conn.execute("SELECT doc_id FROM documents WHERE doc_id LIKE ? LIMIT 3", (ref + "%",)).fetchall()
    if len(rows) != 1:
        raise SystemExit(f"{'no' if not rows else 'more than one'} document matches {ref!r}")
    return rows[0][0]


def cmd_tag(args) -> int:
    from studyapp.index.tagger import StaleProfiles, tag_library

    paths = load_paths()
    directory = index_dir(paths.db)
    if not (directory / "concept_profiles.npz").exists():
        raise SystemExit("no concept profiles yet -- run `studyapp define` first")
    conn = db.connect(paths.db)
    try:
        print("tagging chunks with concepts...")
        try:
            r = tag_library(conn, paths.db, directory, force=args.force, jobs=args.jobs, progress=_counter("documents"))
        except StaleProfiles as e:
            raise SystemExit(str(e))
    finally:
        conn.close()
    print(f"\n  tagged {r.tagged:,} documents ({r.unchanged:,} unchanged): "
          f"{r.chunk_tags:,} chunk tags, {r.doc_tags:,} document tags")
    return 0


def cmd_related(args) -> int:
    from studyapp.index.related import MAX_PER_KIND, MIN_SCORE, build_related
    from studyapp.use.query import load_index

    paths = load_paths()
    directory = index_dir(paths.db)
    if not (directory / "doc_tfidf.npz").exists():
        raise SystemExit("no index yet -- run `studyapp vectors` first")
    conn = db.connect(paths.db)
    try:
        print(f"scoring related documents (score >= {MIN_SCORE}, at most {MAX_PER_KIND} books "
              f"and {MAX_PER_KIND} articles each)...")
        r = build_related(conn, load_index(directory), force=args.force, progress=_counter("documents"))
    finally:
        conn.close()
    if r.skipped:
        print("  current: nothing changed since the last build (--force rebuilds)")
    else:
        print(f"\n  {r.seeds:,} documents, {r.rows:,} stored pairs, {r.seconds / 60:.1f} min")
    return 0


def cmd_eval(args) -> int:
    from studyapp.index.evaluate import book_check, evaluate, fuel_cell_concepts, grid, holdout_signals
    from studyapp.index.tagger import Params

    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        if args.books:
            if not conn.execute("SELECT 1 FROM fuel_cell_books LIMIT 1").fetchone():
                raise SystemExit("V2's labelled books are not in the database: run `studyapp import-legacy`")
            fuel = fuel_cell_concepts(conn)
            print(f"{len(fuel)} active fuel-cell concepts")
            for top in (10, 30):
                r = book_check(conn, fuel, top=top)
                print(f"\ntop {top}:")
                print(f"  fuel-cell books with a fuel-cell concept: {r.fuel_hits}/{r.fuel_books}")
                for lo, hi, hits, n in r.tiers:
                    span = f"V2 signal >= {lo}" if hi is None else f"V2 signal {lo}-{hi}"
                    print(f"    {span:<22} {hits}/{n}" + (f"  ({hits / n:.0%})" if n else ""))
                print(f"  control/modelling books with one (false positives): {r.control_false}/{r.control_books}")
            print("\nV2's categories come from keyword counts; weak-signal 'fuel-cell' books are often other topics.")
            return 0
        h = holdout_signals(conn, paths.db, index_dir(paths.db), share=args.share, seed=args.seed, jobs=args.jobs)
    finally:
        conn.close()
    fmt = lambda s: (f"P@5 {s.p5:.3f} (ceiling {s.ceiling5:.3f})  R@10 {s.r10:.3f}  "  # noqa: E731
                     f"alpha={s.params.alpha} tau={s.params.tau} gamma={s.params.gamma}")
    print(f"{len(h.signals):,} hidden articles judged")
    print("current parameters: " + fmt(evaluate(h, Params())))
    if args.grid:
        print("best of the grid:")
        for s in grid(h)[:10]:
            print("  " + fmt(s))
    return 0


def cmd_tags(args) -> int:
    from studyapp.index.review import tags_of

    conn = db.connect(load_paths().db)
    try:
        doc_id = _resolve_doc(conn, args.doc)
        kind, title = conn.execute("SELECT kind, title FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        tags = tags_of(conn, doc_id)
    finally:
        conn.close()
    print(f"{KIND_TAG.get(kind, kind)}  {doc_id}\n  {title or '(no recorded name)'}")
    if not tags:
        print("\n(no tags -- run `studyapp tag`)")
    for t in tags[: args.top]:
        where = f"from p.{t.first_page}" if t.first_page else ""
        cov = (f"{100 * t.coverage:.0f}% of chunks" if t.coverage is not None
               else "via narrower" if t.origin == "inferred" else "")
        score = f"{t.score:.2f}" if t.score is not None else "  - "
        mark = {"accept": " [accepted]"}.get(t.verdict or "", "")
        print(f"  {score}  {t.origin:<8} {t.label[:50]:<50} {cov:>15}  {where}{mark}")
    return 0


def cmd_review(args) -> int:
    from studyapp.index.review import review_queue, set_verdict
    from studyapp.vocab.build import find_concept

    conn = db.connect(load_paths().db)
    try:
        if args.verdict:
            if not (args.doc and args.concept):
                raise SystemExit("usage: studyapp review accept|reject <hash> <concept>")
            doc_id = _resolve_doc(conn, args.doc)
            cid = find_concept(conn, args.concept)
            if cid is None:
                raise SystemExit(f"no concept has the label {args.concept!r}")
            set_verdict(conn, doc_id, cid, args.verdict)
            print(f"{args.verdict}ed: {args.concept} on {doc_id[:12]}")
            return 0
        queue = review_queue(conn, top=args.top)
    finally:
        conn.close()
    if not queue:
        print("nothing to review")
    shown = None
    for p in queue:
        if p.doc_id != shown:
            shown = p.doc_id
            print(f"\n{p.doc_id[:12]}  {'Book' if p.kind == 'book' else 'Article'}  {(p.title or '')[:80]}")
        page = f"p.{p.first_page}" if p.first_page else ""
        print(f"    {p.score:.2f}  {p.label[:50]:<50} {page:>7}")
    if queue:
        print("\nstudyapp review accept|reject <hash> <concept>")
    return 0


def cmd_fts(args) -> int:
    from studyapp.corpus.fts import build_fts

    conn = db.connect(load_paths().db)
    try:
        print("indexing chunk text for full-text search...")
        r = build_fts(conn, force=args.force, progress=_every(lambda i, n: print(f"  {i:,}/{n:,} documents", flush=True)))
    finally:
        conn.close()
    print(f"  indexed {r.indexed:,} documents ({r.chunks:,} chunks); {r.unchanged:,} unchanged; "
          f"{r.purged:,} rows of removed chunks deleted")
    return 0


def _search_text(words: list[str]) -> str:
    """The shell strips quotes but keeps a quoted group as one argument:
    `studyapp search "cathode flooding" model` -> `"cathode flooding" model`."""
    return " ".join(f'"{w}"' if " " in w.strip() and '"' not in w else w for w in words)


def cmd_search(args) -> int:
    from studyapp.corpus.fts import fts_ready
    from studyapp.use.display import display_title
    from studyapp.use.search import search
    from studyapp.vocab.build import find_concept

    conn = db.connect(load_paths().db)
    try:
        done, total = fts_ready(conn)
        if not done:
            raise SystemExit("no full-text index yet -- run `studyapp fts` first")
        cid = None
        if args.concept:
            cid = find_concept(conn, args.concept)
            if cid is None:
                raise SystemExit(f"no concept has the label {args.concept!r}")
        r = search(conn, _search_text(args.words), top=args.top, kind=args.kind, concept_id=cid,
                   year_from=args.year_from, year_to=args.year_to)
    finally:
        conn.close()
    if done < total:
        print(f"(only {done:,} of {total:,} documents are indexed -- run `studyapp fts`)")
    more = "+" if r.capped else ""
    print(f"{r.query}: {r.n_chunks:,}{more} matching chunks; {len(r.hits)} documents shown")
    for i, h in enumerate(r.hits, 1):
        where = f"p.{h.page}" if h.page else f"chunk {h.chunk_seq}"
        refs = "  [only in its references]" if h.in_references else ""
        print(f"\n{i:3}  {KIND_TAG.get(h.kind, h.kind)}  {h.doc_id[:12]}  {display_title(h.title, h.doc_id)[:80]}")
        count = f"{h.n_chunks}{'+' if r.capped else ''}"        # counted among the capped chunks only
        print(f"     {where} ({count} matching chunk{'s' if h.n_chunks != 1 or r.capped else ''}){refs}")
        print(f"     \"{h.snippet}\"")
    if r.facets:
        print("\nconcepts in the matching passages (documents):")
        print("  " + "; ".join(f"{label} ({n})" for _, label, n in r.facets))
    return 0


def cmd_recommend(args) -> int:
    from studyapp.use.display import display_title
    from studyapp.use.recommend import recommend

    conn = db.connect_readonly(load_paths().db)
    try:
        doc_id = _resolve_doc(conn, args.doc)
        kind, title = conn.execute("SELECT kind, title FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        r = recommend(conn, doc_id, top=args.top, kind=args.kind, include_read=args.include_read)
    finally:
        conn.close()
    print(f"{KIND_TAG.get(kind, kind)}  {doc_id}\n  {display_title(title, doc_id)}")
    if r.stale:
        print("  (the library changed since these were computed: `studyapp related` brings them up to date)")
    if r.seed_concepts:
        print("  concepts: " + "; ".join(r.seed_concepts[:8]))
    for i, x in enumerate(r.recs, 1):
        why = []
        if x.shared:
            why.append("shares " + ", ".join(x.shared[:3]) + (f" +{len(x.shared) - 3}" if len(x.shared) > 3 else ""))
        if x.citation:
            why.append(x.citation)
        if x.text:
            why.append(f"text {x.text:.2f}")
        print(f"\n{i:3}  {x.score:.2f}  {KIND_TAG.get(x.kind, x.kind)}  {x.doc_id[:12]}  {display_title(x.title, x.doc_id)[:70]}")
        print(f"           {'; '.join(why)}")
    if r.duplicates:
        print("\npossible duplicates (near-identical text):")
        for d, t, c in r.duplicates:
            print(f"  {c:.3f}  {d[:12]}  {display_title(t, d)[:70]}")
    return 0


def cmd_meta(args) -> int:
    from datetime import datetime, timezone

    from studyapp.corpus.doi_match import doi_source, set_owner_doi
    from studyapp.ingest.names import owner_titles, set_owner_title

    conn = db.connect(load_paths().db)
    try:
        doc_id = _resolve_doc(conn, args.doc)
        if args.doi is not None:
            try:
                changed = set_owner_doi(conn, doc_id, args.doi)
            except ValueError:
                raise SystemExit(f"not a DOI: {args.doi!r} (give a DOI, none or reset)") from None
            for other in changed.others:
                print(f"  warning: {other[:12]} already has this DOI (a second copy?)")
            if changed.made_article:
                print("  now an article (was filed as a book)")
        if args.title is not None:
            try:
                set_owner_title(conn, doc_id, args.title)
            except ValueError:
                raise SystemExit("--title: give a title, or reset (an empty title is not one)") from None
        doi, source = conn.execute("SELECT doi FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()[0], \
            doi_source(conn, doc_id)
        title = conn.execute("SELECT title FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()[0]
        title_owned = doc_id in owner_titles(conn)
        if args.status or args.rating is not None or args.note is not None:
            if args.rating is not None and not 1 <= args.rating <= 5:
                raise SystemExit("--rating is 1 to 5")
            with conn:
                conn.execute("INSERT INTO user_meta(doc_id) VALUES (?) ON CONFLICT(doc_id) DO NOTHING", (doc_id,))
                for column, value in (("read_status", args.status), ("rating", args.rating), ("notes", args.note)):
                    if value is not None:
                        conn.execute(f"UPDATE user_meta SET {column} = ? WHERE doc_id = ?", (value, doc_id))
                conn.execute("UPDATE user_meta SET updated_at = ? WHERE doc_id = ?",
                             (datetime.now(timezone.utc).isoformat(timespec="seconds"), doc_id))
        row = conn.execute("SELECT read_status, rating, notes, updated_at FROM user_meta WHERE doc_id = ?",
                           (doc_id,)).fetchone()
    finally:
        conn.close()
    status, rating, note, at = row or (None, None, None, None)
    print(f"{doc_id}\n  status: {status or '-'}   rating: {rating or '-'}   updated: {at or '-'}")
    print(f"  title: {title or '-'}" + (" (set by you)" if title_owned else ""))
    if note:
        print(f"  note: {note}")
    print(f"  doi: {doi} ({source})" if doi else "  doi: none (set by you)" if source else "  doi: -")
    return 0


def cmd_export(args) -> int:
    from studyapp.use.export_obsidian import export_vault

    paths = load_paths()
    out = args.out or paths.root / "notes"
    kinds = tuple(k for k in ("book", "article") if not (k == "article" and args.no_articles))
    conn = db.connect(paths.db)
    try:
        related = None
        if args.related:
            from studyapp.index.related import is_current
            from studyapp.use.recommend import NoRecommendations, recommend
            if not is_current(conn):
                print("note: the stored recommendations predate the last library change (or were never built): "
                      "run `studyapp related` first for up-to-date Related sections")

            def related(d: str) -> list[str]:
                try:
                    return [x.doc_id for x in recommend(conn, d, top=args.related, check_stale=False).recs]
                except NoRecommendations:       # added since the last `related`
                    return []
        # a book PDF is in ../books until Move-Pdf.ps1 moves it to the archive drive
        pdf_dirs = {"article": [paths.articles_dir],
                    "book": [paths.books_dir, *([paths.book_archive_dir] if paths.book_archive_dir else [])]}
        print(f"exporting notes to {out} ...")
        r = export_vault(conn, out, pdf_dirs=pdf_dirs, kinds=kinds, related=related, prune=args.prune,
                         progress=_every(lambda i, n: print(f"  {i:,}/{n:,} notes", flush=True)))
    finally:
        conn.close()
    print("  " + ", ".join(f"{n:,} {folder}" for folder, n in r.notes.items()))
    print(f"  {r.written:,} files written, {r.unchanged:,} unchanged")
    if r.renamed:
        print(f"  {len(r.renamed):,} notes moved to a new name (title changed), your text with them")
        for old, new in r.renamed[:10]:
            print(f"    {old.name} -> {new.name}")
    for path in r.skipped:
        print(f"  [kept: your file, not overwritten] {path}")
    if r.pruned:
        print(f"  {len(r.pruned):,} notes no longer generated were deleted (nothing written below their marker)")
    for path in r.stale[:20]:
        print(f"  [no longer generated, kept] {path}")
    if len(r.stale) > 20:
        print(f"  ... and {len(r.stale) - 20:,} more; --prune deletes those with nothing below the marker")
    print(f"open {out} as a vault in Obsidian; start from INDEX.md")
    return 0


def _fmt(x: float | None) -> str:
    return "   -" if x is None else f"{x:4.2f}"


def cmd_prompts(args) -> int:
    from studyapp.use.export_prompts import export_prompts, prompt_files
    from studyapp.use.prompts import Params, Ranker, evaluate, grid, import_baseline, import_list, read_spec
    from studyapp.use.query import load_index
    from studyapp.vocab.profiles import load_profiles, restrict

    paths = load_paths()
    vault = args.vault or paths.root / "notes"
    if args.import_baseline:
        conn = db.connect(paths.db)
        try:
            counts = import_baseline(conn, args.import_baseline)
        finally:
            conn.close()
        print(f"imported the V2/V3 results of {len(counts)} lists ({sum(counts.values()):,} rows)")
        return 0
    if args.import_list:
        prompt, file = args.import_list
        conn = db.connect(paths.db)
        try:
            stored, missed = import_list(conn, prompt, Path(file))
        finally:
            conn.close()
        print(f"{stored} documents from {file} stored as relevant for '{prompt}'")
        for line in missed:
            print(f"  [no unique match] {line}")
        return 0

    files = prompt_files(vault)
    if not files:
        raise SystemExit(f"no prompts in {vault / 'prompts' / 'prompts'}: write one prompt per note there")
    directory = index_dir(paths.db)
    if not (directory / "doc_tfidf.npz").exists():
        raise SystemExit("no index yet -- run `studyapp vectors` first")
    index = load_index(directory)
    readonly = args.eval or args.grid
    conn = db.connect_readonly(paths.db) if readonly else db.connect(paths.db)
    try:
        profiles = None
        if (directory / "concept_profiles.npz").exists():
            active = {c for (c,) in conn.execute("SELECT concept_id FROM concepts WHERE status = 'active'")}
            profiles = restrict(load_profiles(directory), active)
        ranker = Ranker(conn, index, profiles)
        if readonly:
            specs = {f.stem: read_spec(f) for f in files}
            if args.grid:
                best = grid(conn, ranker, specs)
                print("best parameters on the judged prompts (objective: recall@30, + precision@30 "
                      "once there are 'not relevant' ticks):")
                for score, params in best[:10]:
                    print(f"  {score:.3f}  {params}")
                print(f"  current: {Params()}")
            rows = evaluate(conn, ranker, specs)
            if not rows:
                print("nothing judged yet: tick results in the vault, or `--import-list PROMPT FILE`")
                return 0
            print(f"\n{'prompt':32} {'kind':8} {'engine':6} {'P@10':>4} {'P@30':>4} {'R@30':>4} {'judged@30':>9} {'relevant':>8}")
            for r in rows:
                print(f"{r.prompt[:32]:32} {r.kind:8} {r.engine:6} {_fmt(r.p10)} {_fmt(r.p30)} {_fmt(r.r30)} "
                      f"{r.judged30:9} {r.relevant:8}")
            return 0
        print(f"ranking {len(files)} prompts from {vault / 'prompts' / 'prompts'} ...")
        r = export_prompts(conn, ranker, vault, top=args.top, passages=not args.no_passages, progress=lambda i, n: print(f"\r  {i:,}/{n:,} prompts", end="", flush=True))
    finally:
        conn.close()
    print(f"\n  {r.prompts} reading lists: {r.written} written, {r.unchanged} unchanged")
    if r.ticks_added or r.ticks_removed:
        print(f"  your ticks: {r.ticks_added} recorded, {r.ticks_removed} withdrawn")
    for path in r.skipped:
        print(f"  [kept: your file, not overwritten] {path}")
    for path in r.stale:
        print(f"  [no prompt any more, kept] {path}")
    print(f"open {vault / 'prompts' / 'results' / 'INDEX.md'}")
    return 0


def cmd_cite(args) -> int:
    from studyapp.corpus.citations import cited_by, cites

    conn = db.connect(load_paths().db)
    try:
        doc_id = _resolve_doc(conn, args.doc)
        kind, title, doi = conn.execute("SELECT kind, title, doi FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        out, back = cites(conn, doc_id), cited_by(conn, doc_id)
        n_refs = conn.execute("SELECT count(*) FROM citations WHERE src_doc = ?", (doc_id,)).fetchone()[0]
    finally:
        conn.close()
    print(f"{KIND_TAG.get(kind, kind)}  {doc_id}\n  {title or '(no recorded name)'}" + (f"\n  doi:{doi}" if doi else ""))
    if not n_refs and not out:
        print("\n(no citations recorded -- run `studyapp enrich`)")
    for heading, items in ((f"Cites, in your library ({len(out)} of {n_refs} DOIs it cites)", out),
                           (f"Cited by, in your library ({len(back)})", back)):
        print(f"\n{heading}:")
        for item in items:
            print(f"  {KIND_TAG.get(item.kind, item.kind):<7}  {item.doc_id}  {(item.title or '')[:70]}")
        if not items:
            print("  (none)")
    return 0


def cmd_missing(args) -> int:
    import csv

    from studyapp.corpus.citations import missing

    conn = db.connect(load_paths().db)
    try:
        items = missing(conn, args.min, None if args.csv else args.top)
    finally:
        conn.close()
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["citers", "doi", "url", "reference"])
            w.writerows([m.citers, m.doi, f"https://doi.org/{m.doi}", m.label] for m in items)
        print(f"{len(items):,} DOIs cited by >= {args.min} of your documents and not in the library -> {args.csv}")
        return 0
    print(f"Cited by >= {args.min} of your documents, not in the library (top {len(items)}):\n")
    for m in items:
        print(f"{m.citers:>4}  https://doi.org/{m.doi}")
        if m.label:
            print(f"      {m.label[:160]}")
    return 0


def cmd_coverage(args) -> int:
    import csv

    from studyapp.use.coverage import coverage

    conn = db.connect_readonly(load_paths().db)
    try:
        items = coverage(conn)
    finally:
        conn.close()
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["concept_id", "label", "source", "demand", "books", "sub_books", "articles", "sub_articles",
                        "found_articles", "chunks", "definition", "mined_score", "gap", "flags"])
            w.writerows([c.concept_id, c.label, c.source, c.demand, c.books, c.sub_books, c.articles, c.sub_articles,
                         c.found_articles, c.chunks, c.definition or "",
                         "" if c.mined_score is None else f"{c.mined_score:.3f}", f"{c.gap:.3f}", " ".join(c.flags)]
                        for c in items)
        print(f"{len(items):,} active concepts, thinnest first -> {args.csv}")
        return 0
    shown = [c for c in items if args.flag in c.flags] if args.flag else [c for c in items if c.demand > 0]
    counts = {f: sum(1 for c in items if f in c.flags) for f in ("no-book", "wiki-only", "no-definition", "few-sources")}
    print(f"{len(items):,} active concepts: " + ", ".join(f"{n:,} {f}" for f, n in counts.items()))
    what = f"flagged {args.flag}" if args.flag else "with demand"
    print(f"\nThinnest {min(args.top, len(shown))} of {len(shown):,} {what} "
          "(demand = articles with it as a keyword; books and articles: substantive/tagged)\n")
    print(f"{'gap':>5} {'demand':>6} {'books':>9} {'articles':>9}  {'definition':10} concept  [flags]")
    for c in shown[:args.top]:
        print(f"{c.gap:5.2f} {c.demand:6} {f'{c.sub_books}/{c.books}':>9} {f'{c.sub_articles}/{c.articles}':>9}  "
              f"{c.definition or '-':10} {c.label}  [{', '.join(c.flags)}]")
    return 0


_UNSHOWN_RE = re.compile(r"[\x00-\x1f\x7f-\x9f\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")


def _shown(text: str) -> str:
    """`text` fit for the terminal: control and invisible format characters escaped
    (a DOI read with a backspace printed as 'bmj.n7 -> bmj.n71', the terminal erasing the 1)."""
    return _UNSHOWN_RE.sub(lambda m: m.group().encode("unicode_escape").decode("ascii"), text)


def cmd_crossref(args) -> int:
    from studyapp.corpus import crossref
    from studyapp.corpus.citations import missing
    from studyapp.corpus.doi_match import learn_dois

    conn = db.connect(load_paths().db)
    try:
        if args.offline:
            print("offline: Crossref not asked (`studyapp acquisitions` uses what is cached)")
        else:
            dois = [m.doi for m in missing(conn, args.min, None)]
            r = crossref.lookup(conn, dois, crossref.client(), force=args.force,
                                progress=_counter("DOIs"))
            if r.asked:
                print()
            print(f"{len(dois):,} papers cited by >= {args.min} of your documents and not in the library: "
                  f"{r.asked:,} asked ({r.requests} requests): {r.found:,} found, {r.not_found:,} unknown to Crossref"
                  + (f", {r.failed:,} in requests that failed (tried again next run)" if r.failed else "")
                  + (f", {r.skipped} skipped (a comma in the DOI)" if r.skipped else "")
                  + f"; {len(dois) - r.asked - r.skipped:,} already cached")
            # Records cached before retraction checks existed (v19): asked once, for just that.
            checked = crossref.checks(conn, dois)
            unchecked = [d for d in dois if d.lower() not in checked]
            if unchecked:
                c = crossref.check_retractions(conn, unchecked, crossref.client())
                print(f"retraction status of {c.asked:,} cached paper(s) asked ({c.requests} requests)"
                      + (f", {c.failed:,} failed (tried again next run)" if c.failed else ""))
            gone = len(crossref.retracted_dois(conn) & set(dois))
            if gone:
                print(f"{gone:,} of them retracted: left off the acquisition list")
            # DOIs Crossref doesn't know: real elsewhere (arXiv, DataCite), or cut short when read.
            due = crossref.registry_due(conn, dois)
            if due:
                g = crossref.check_registry(conn, due, crossref.registry_client(),
                                            progress=_counter("DOIs", "doi.org: "))
                print(("\n" if g.asked - g.failed else "")
                      + f"doi.org asked about {g.asked:,} DOI(s) unknown to Crossref: {g.found:,} registered elsewhere"
                      + (f", {g.failed:,} failed (tried again next run)" if g.failed else ""))
            nowhere = len(crossref.unregistered_dois(conn) & set(dois))
            if nowhere:
                print(f"{nowhere:,} DOI{' unknown to Crossref exists' if nowhere == 1 else 's unknown to Crossref exist'}"
                      " nowhere (cut short in a reference list): left off the acquisition list")
        # Downloaded papers whose PDF shows no DOI on page 1: matched to the cached records.
        m = learn_dois(conn)
        ambiguous = [(d, conn.execute("SELECT title FROM documents WHERE doc_id = ?", (d,)).fetchone()[0])
                     for d in m.ambiguous]
    finally:
        conn.close()
    for x in m.reread:                  # page 1 read again by today's rules (arXiv stamps, misread DOIs)
        print(_shown(f"  page 1: {(x.title or x.doc_id)[:80]}: {x.old or 'no DOI'} -> {x.doi or 'no DOI'}"))
    if m.reread:
        print(f"{len(m.reread):,} DOI{'' if len(m.reread) == 1 else 's'} read again from page 1")
    for x in m.learned:
        print(_shown(f"  learned: {(x.title or x.doc_id)[:80]} -> {x.doi}"))
    for d, title in ambiguous:          # matches several papers: the owner decides (`meta --doi`)
        print(_shown(f"  ambiguous: {(title or '')[:80]} ({d[:12]})"))
    n = len(m.learned)
    print(f"{n:,} DOI{'' if n == 1 else 's'} learned from Crossref titles"
          + (f"; {len(m.ambiguous):,} ambiguous (left alone)" if m.ambiguous else ""))
    return 0


def cmd_acquisitions(args) -> int:
    import csv

    from studyapp.corpus.doi_match import doi_records
    from studyapp.use.acquisitions import (acquisitions, ghost_missing, retracted_missing, serial_missing,
                                           unregistered_missing)

    conn = db.connect_readonly(load_paths().db)
    try:
        items = acquisitions(conn, args.min, None if args.csv else args.top)
        learned = sum(1 for r in doi_records(conn) if r.source == "crossref-title")
        retracted = len(retracted_missing(conn, args.min))
        nowhere = len(unregistered_missing(conn, args.min))
        serial = len(serial_missing(conn, args.min))
        ghost = len(ghost_missing(conn, args.min))
    finally:
        conn.close()
    if retracted:
        print(f"({retracted:,} retracted paper{'' if retracted == 1 else 's'} left off the list)")
    if nowhere:
        print(f"({nowhere:,} DOI{' that exists' if nowhere == 1 else 's that exist'} nowhere left off the list: "
              "cut short in a reference list)")
    if serial:
        print(f"({serial:,} DOI{'' if serial == 1 else 's'} of a whole journal or series left off the list: "
              "papers' DOIs cut back to their journal's)")
    if ghost:
        print(f"({ghost:,} DOI{'' if ghost == 1 else 's'} that reference managers attach to unrelated references "
              "left off the list)")
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["rank", "score", "citers", "doi", "url", "title", "container", "year", "type", "authors",
                        "cited_by_worldwide", "concepts", "thin", "maybe_held_doc", "reference"])
            w.writerows([n, f"{a.score:.2f}", a.citers, a.doi, f"https://doi.org/{a.doi}", a.title or "",
                         a.container or "", a.year or "", a.type or "", "; ".join(a.authors), a.cited_by or "",
                         "; ".join(a.concepts), "; ".join(a.thin), a.held or "", a.label]
                        for n, a in enumerate(items, 1))
        print(f"{len(items):,} papers cited by >= {args.min} of your documents, best first -> {args.csv}")
        return 0
    print(f"Papers cited by >= {args.min} of your documents that the library lacks, core topics first "
          f"(top {len(items)}):\n")
    for n, a in enumerate(items, 1):
        print(f"{n:>4}. {a.score:5.1f}  {a.citers:>3} citers  https://doi.org/{a.doi}")
        if a.title:
            meta = " · ".join(x for x in (a.container, str(a.year) if a.year else None, a.type) if x)
            print(f"        {a.title[:150]}" + (f"  ({meta})" if meta else ""))
        elif a.label:
            print(f"        {a.label[:150]}")
        notes = []
        if a.concepts:
            notes.append("from " + ", ".join(a.concepts))
        if a.thin:
            notes.append("thin: " + ", ".join(a.thin))
        if a.held:
            notes.append(f"{'' if a.held_sure else 'maybe '}in the library{' (its book)' if a.held_via == 'book' else ''}: {a.held[:12]}")
        if notes:
            print("        " + " · ".join(notes))
    if not any(a.title for a in items):
        print("\n(no Crossref titles yet: `studyapp crossref` looks them up)")
    if learned:
        print(f"\n{learned:,} DOI{'' if learned == 1 else 's'} learned from Crossref titles (listed in the report)")
    return 0


def cmd_trends(args) -> int:
    import csv

    from studyapp.use.trends import RECENT, sparkline, trends
    from studyapp.vocab.build import find_concept

    conn = db.connect_readonly(load_paths().db)
    try:
        r = trends(conn)
        cid = None
        if args.concept:
            cid = find_concept(conn, args.concept)
            if cid is None:
                raise SystemExit(f"no concept has the label {args.concept!r}")
    finally:
        conn.close()
    head = [p + ("*" if p == r.partial else "") for p in r.periods]
    if args.csv:
        with open(args.csv, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["concept_id", "label", "status", "change_log2", "first", "recent", "base", *r.periods])
            w.writerows([t.concept_id, t.label, t.status, f"{t.change:.3f}", t.first or "", t.recent, t.base, *t.counts]
                        for t in r.concepts)
        print(f"{len(r.concepts):,} concepts, articles per half-year -> {args.csv}")
        return 0
    print("Dated articles per half-year" + (" (* still running)" if r.partial else "") + ":")
    print("  " + "  ".join(f"{p:>7}" for p in head))
    print("  " + "  ".join(f"{n:>7,}" for n in r.articles))
    print(f"  ({r.before:,} dated before {r.periods[0]}, {r.undated:,} with a year only)")

    def line(t) -> str:
        return (f"  {sparkline(t.shares)}  x{2 ** t.change:5.1f}  {t.recent:>4} / {t.base:<4}  {t.label}")

    if cid is not None:
        t = next((t for t in r.concepts if t.concept_id == cid), None)
        if t is None:
            print(f"\nno dated article has it as an author keyword")
            return 0
        print(f"\n{t.label}: {t.status}, first article {t.first or '-'}")
        print("  " + "  ".join(f"{p:>7}" for p in head))
        print("  " + "  ".join(f"{c:>7,}" for c in t.counts))
        print("  " + "  ".join(f"{s:>7.1%}" for s in t.shares))
        print(f"  {sparkline(t.shares)}   last {RECENT} half-years vs the ones before: x{2 ** t.change:.1f}")
        return 0
    lists = [args.list] if args.list else ["rising", "falling", "new"]
    for status in lists:
        items = r.listed(status)
        print(f"\n{status} ({len(items):,}); sparkline per concept, change in share, articles now / before:")
        for t in items[:args.top]:
            print(line(t))
    return 0


def cmd_queue(args) -> int:
    from studyapp.use.display import display_title
    from studyapp.use.export_reports import concept_note_names
    from studyapp.use.queue import knowledge, queue, read_queue_ticks

    paths = load_paths()
    note = (args.vault or paths.root / "notes") / "reports" / "queue.md"
    conn = db.connect_readonly(paths.db)
    try:
        ticks = read_queue_ticks(note, lambda: concept_note_names(conn)) or {}
        stored = knowledge(conn)
        q = queue(conn, ticks, top=args.top)
    finally:
        conn.close()
    pending = sum(1 for cid, v in ticks.items() if stored.get(cid) != v)
    print(f"{len(q.open):,} open gaps · {len(q.known):,} known · {len(q.skipped):,} not interested "
          f"(tick them in {note})")
    if pending:
        print(f"  your ticks in the note: {pending:,} not yet stored, applied here (`studyapp reports` stores them)")
    for n, g in enumerate(q.open[:args.top], 1):
        print(f"\n{n:4}  {g.label}   keyword of {g.demand:,} articles · {g.books:,} books, {g.articles:,} articles")
        if g.definition:
            print(f"      {g.definition}")
        if g.book:
            where = f", pp. {g.book.pages[0]}–{g.book.pages[1]}" if g.book.pages else ""
            print(f"      book:    {display_title(g.book.title, g.book.doc_id)[:90]}{where}")
        if g.article:
            print(f"      article: {display_title(g.article.title, g.article.doc_id)[:90]}")
    return 0


def cmd_dossier(args) -> int:
    from studyapp.use.dossier import dossier, write_dossier
    from studyapp.vocab.build import find_concept

    paths = load_paths()
    vault = args.vault or paths.root / "notes"
    conn = db.connect_readonly(paths.db)
    try:
        cid = find_concept(conn, args.concept)
        if cid is None:
            print(f"no concept has the label {args.concept!r} (try `studyapp search` or `studyapp concept`)")
            return 1
        d = dossier(conn, cid, per=args.per, settings=args.settings)
        path, status = write_dossier(conn, d, vault)
    finally:
        conn.close()
    settings = sum(1 for s in d.settings if s.count and s.concept_id is not None)
    missing = sum(1 for c in d.cited if c.doc_id is None)
    print(f"{d.label}: {d.articles:,} articles in {settings} settings; {len(d.cited)} most-cited works "
          f"({missing} not in the library)")
    if status == "skipped":
        print(f"not written: {path} is your own file (no marker line); rename it and run again")
        return 1
    print(f"{status}: {path}")
    return 0


def cmd_synth(args) -> int:
    from studyapp.synth import nli
    from studyapp.synth.note import note_path, read_ticks, save_ticks, write_note
    from studyapp.synth.pipeline import NotVerbatim, question_key, store, synthesize
    from studyapp.use.query import load_index

    paths = load_paths()
    vault = args.vault or paths.root / "notes"
    models = nli.model_dir(paths.db)
    if args.get_models:
        n = nli.download(models, progress=lambda name: print(f"downloading {name} ...", flush=True))
        print(f"{'installed' if n else 'already installed'}: {models}")
        return 0
    if args.eval:
        return _synth_eval(paths, vault)
    if not args.question:
        print("give a question in quotes (or --eval, --get-models)")
        return 1
    model = None
    if not args.no_nli:
        try:
            model = nli.Nli(models)
        except nli.NoModel as e:
            print(f"without the entailment model: {e}")
    conn = db.connect(paths.db)
    try:
        path = note_path(vault, " ".join(args.question.split()), args.about)
        key = question_key(args.question, args.about)
        if n := save_ticks(conn, key, *read_ticks(path, key)):
            print(f"{n} ticks read from the note")
        try:
            s = synthesize(conn, load_index(paths.db.parent / "vectors"), args.question, about=args.about, also=args.also, nli=model,
                           find_ideas=not args.no_ideas, progress=lambda what: print(f"{what} ...", flush=True))
        except NotVerbatim as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        path, status = write_note(conn, s, vault)
        if status != "skipped":
            store(conn, s)
    finally:
        conn.close()
    print(f"{len(s.claims)} claims from {len({c.doc_id for c in s.claims})} documents in {len(s.themes)} themes; "
          f"{len(s.contrasts)} stated trade-offs, {len(s.gaps)} gaps, {len(s.ideas)} ideas")
    if status == "skipped":
        print(f"not written: {path} is your own file (no marker line); rename it and run again")
        return 1
    print(f"{status}: {path}")
    return 0


def _synth_eval(paths, vault) -> int:
    from studyapp.synth.evidence import Abstracts, retrieve
    from studyapp.synth.goldset import gold_sets, recall
    from studyapp.synth.question import decompose
    from studyapp.use.query import load_index, rank

    conn = db.connect_readonly(paths.db)
    try:
        gold = gold_sets(conn, vault)
        if not gold:
            print(f"no synthesis note of yours with a question and linked articles in {vault / 'syntheses'}")
            return 1
        index, abstracts, at = load_index(paths.db.parent / "vectors"), Abstracts(conn), (20, 50, 80, 150)
        print("recall of the articles you chose, in the first " + " / ".join(map(str, at)) + ":")
        total = {"query": [0.0] * len(at), "synth": [0.0] * len(at)}
        for g in gold:
            print(f"\n{g.name} ({len(g.docs)} articles)")
            text = f"{g.about or ''} {g.question}".strip()
            runs = {"query": [h.doc_id for h in rank(index, conn, text, top=max(at), kind="article", passages=0).hits],
                    "synth": [d.doc_id for d in retrieve(conn, index, decompose(conn, g.question, g.about), abstracts=abstracts,
                                                         pool={"article": max(at)}, chunks=False).docs]}
            for name, ranked in runs.items():
                r = [recall(ranked, g.docs, n) for n in at]
                total[name] = [a + b for a, b in zip(total[name], r)]
                print(f"  {name}: " + " / ".join(f"{x:.2f}" for x in r))
        print("\nmean")
        for name, r in total.items():
            print(f"  {name}: " + " / ".join(f"{x / len(gold):.2f}" for x in r))
    finally:
        conn.close()
    return 0


def cmd_ideas(args) -> int:
    from studyapp.index.tagger import load_lexicon
    from studyapp.synth.discover import evaluate, ideas
    from studyapp.synth.pipeline import with_quotes
    from studyapp.use.display import display_title
    from studyapp.vocab.build import find_concept

    conn = db.connect_readonly(load_paths().db)
    try:
        if args.eval:
            r = evaluate(conn, args.year)
            print(f"graph of {r.before:,} articles before {args.year}; {r.links:,} of {r.pairs:,} unlinked pairs were linked by "
                  f"{r.after:,} articles of {args.year} (chance: {r.links / max(1, r.pairs):.2%})")
            print(f"{'score':<12}{'P@100':>8}{'P@1000':>8}{'matched AUC':>13}{'P@10 per concept':>18}")
            for name, p100, p1000, auc, seed in r.rows:
                print(f"{name:<12}{p100:>8.2f}{p1000:>8.3f}{auc:>13.3f}{seed:>18.3f}")
            print("matched AUC compares pairs of equal popularity: 0.5 is chance")
            return 0
        if not args.concept:
            print("give a concept (or --eval)")
            return 1
        ids = []
        for text in args.concept:
            cid = find_concept(conn, text)
            if cid is None:
                print(f"no concept has the label {text!r} (try `studyapp concept`)")
                return 1
            ids.append(cid)
        labels = dict(conn.execute("SELECT concept_id, pref_label FROM concepts"))
        found = ideas(conn, ids[:1], target=ids[1] if len(ids) > 1 else None, top=args.top)
        if not found:
            print("nothing: the concept needs at least 3 keyword articles and shared neighbours")
            return 0
        titles = dict(conn.execute("SELECT doc_id, title FROM documents"))
        for n, i in enumerate(with_quotes(conn, found, load_lexicon(conn)) if args.quotes else found, 1):
            print(f"{n:>3}. {labels[i.a]} ~ {labels[i.c]}  (score {i.plausibility:.2f}; "
                  f"{'10 or more' if i.together >= 10 else i.together} passages name both)")
            print(f"      via {', '.join(labels[b] for b, _ in i.bridges) or 'nothing they share'}")
            for b, x, y in i.quotes:
                for c in (x, y):
                    print(f"      [{labels[b]}] \"{c.text}\" - {display_title(titles.get(c.doc_id), c.doc_id)[:70]}"
                          + (f", p. {c.page}" if c.page is not None else ""))
    finally:
        conn.close()
    return 0


def cmd_flashcards(args) -> int:
    from studyapp.use.export_reports import concept_note_names
    from studyapp.use.flashcards import cards, write_anki
    from studyapp.use.queue import knowledge, read_queue_ticks

    paths = load_paths()
    out = args.out or paths.db.parent / "anki.txt"
    note = (args.vault or paths.root / "notes") / "reports" / "queue.md"
    conn = db.connect_readonly(paths.db)
    try:
        ticks = read_queue_ticks(note, lambda: concept_note_names(conn)) or {}
        stored = knowledge(conn)
        result = cards(conn, ticks)
    finally:
        conn.close()
    write_anki(result, out)
    pending = sum(1 for cid, v in ticks.items() if stored.get(cid) != v)
    if pending:
        print(f"  your ticks in the queue note: {pending:,} not yet stored, applied here (`studyapp reports` stores them)")
    acronyms = sum(1 for c in result if "acronym" in c.tags)
    print(f"{len(result):,} cards ({len(result) - acronyms:,} definitions, {acronyms:,} acronyms) -> {out}")
    print("  in Anki: File > Import this file; importing it again updates the cards and keeps their reviews")
    return 0


def cmd_reports(args) -> int:
    from studyapp.use.export_reports import export_reports

    paths = load_paths()
    vault = args.vault or paths.root / "notes"
    conn = db.connect(paths.db)              # the queue note's ticks are stored (owner data)
    try:
        result = export_reports(conn, vault, min_citers=args.min)
    finally:
        conn.close()
    print(f"reports in {vault / 'reports'}: {result.written} written, {result.unchanged} unchanged")
    for path in result.skipped:
        print(f"  [kept your file] {path}: it has no studyapp marker, so the report wasn't written there")
    return 0


def _incoming_folder(paths, corpus: str):
    """Where new downloads are dropped: articles/ or books/ (never the archive)."""
    return paths.articles_dir if corpus == "articles" else paths.books_dir


def _run_retractions(conn, paths, args) -> int:
    """Remove the library's retracted documents, then delete retracted new downloads.
    Returns how many documents left the library."""
    from studyapp.corpus import crossref
    from studyapp.prep.retraction import purge_library, screen_incoming

    offline = getattr(args, "offline", False)
    api = None if offline else crossref.client()
    asked = _counter("DOIs", "Crossref: ")
    p = purge_library(conn, paths, api, dry_run=args.dry_run, force=getattr(args, "force", False), progress=asked)
    if p.asked.asked:
        print()
    print(f"library: {len(p.removed):,} retracted document(s) "
          f"{'would be removed' if args.dry_run else 'removed'}"
          + (f"; Crossref asked about {p.asked.asked:,} DOIs ({p.asked.requests} requests)" if p.asked.asked else "")
          + (f", {p.asked.failed:,} failed (asked again next run)" if p.asked.failed else "")
          + ("; offline: Crossref not asked" if offline else ""))
    for r in p.removed:
        print(f"  [{r.reason:<8}] {(r.title or r.name or r.doc_id)[:90]}  {r.doc_id[:12]}  {r.action}"
              + ("  (PDF not found: delete it by hand if it turns up)" if r.file_missing else ""))
    for doc_id, title, doi, theirs in p.disagree:      # Crossref flags the DOI, but it may not be this paper's
        print(f"  flagged by Crossref, title disagrees (left alone): {(title or doc_id)[:70]}  {doi}\n"
              f"      Crossref: {(theirs or '')[:90]}")
    s = screen_incoming(conn, _incoming_folder(paths, args.corpus), args.corpus, api, dry_run=args.dry_run)
    print(f"new downloads: {s.screened:,} screened, {len(s.refused):,} retracted "
          f"{'would be deleted' if args.dry_run else 'deleted'}")
    for r in s.refused:
        print(f"  [{r.reason:<8}] {(r.name or '')[:90]}  {r.action}")
    for name, doi, theirs in s.disagree:
        print(f"  flagged by Crossref, title disagrees (kept): {name[:70]}  {doi}\n      Crossref: {(theirs or '')[:90]}")
    return 0 if args.dry_run else len(p.removed)


def cmd_retracted(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        removed = _run_retractions(conn, paths, args)
    finally:
        conn.close()
    if removed:     # the TF-IDF index holds their rows until rebuilt; `add` does this as its last step
        print("rebuilding the vectors without them")
        return cmd_vectors(argparse.Namespace(jobs=args.jobs, force=False))
    return 0


def _human(n: int) -> str:
    for unit, scale in (("GB", 1e9), ("MB", 1e6), ("KB", 1e3)):
        if n >= scale:
            return f"{n / scale:.1f} {unit}"
    return f"{n} B"


def _run_dedupe(conn, paths, args) -> None:
    from studyapp.prep.dedupe import dedupe
    from studyapp.prep.fingerprint import update_fingerprints

    folder = _incoming_folder(paths, args.corpus)
    n = update_fingerprints(conn, progress=_every(lambda i, n: print(f"  fingerprints {i:,}/{n:,}", flush=True)))
    if n:
        print(f"  fingerprinted {n:,} library document(s)")
    r = dedupe(conn, folder, args.corpus, dry_run=args.dry_run, threshold=getattr(args, "threshold", 0.95))
    print(f"dedupe {folder}: {len(r.unique):,} new, {len(r.duplicates):,} duplicate(s)")
    for d in r.duplicates:
        print(f"  [{d.tier:<13}] {d.name[:60]:<60} = {d.keeper[:16]}...  {d.action}")
    if r.unscreened:
        print(f"  {len(r.unscreened):,} file(s) have no text layer and matched nothing exactly "
              f"(scans): could not be screened by content")


def _run_compress(conn, paths, args) -> None:
    from studyapp.prep.compress import compress

    folders = [_incoming_folder(paths, args.corpus)]
    if getattr(args, "library", False) and args.corpus == "books" and paths.book_archive_dir:
        folders.append(paths.book_archive_dir)

    def progress(i, total, row):
        print(f"  [{i:>4}/{total}] {row['status']:<16} {_human(row['in_bytes']):>9} -> "
              f"{_human(row['out_bytes']):>9}  {row['file'][:60]}")

    r = compress(conn, paths, folders, preset=args.preset, jobs=args.jobs, library=getattr(args, "library", False),
                 limit=getattr(args, "limit", None), dry_run=args.dry_run, force=getattr(args, "force", False),
                 progress=progress)
    print(f"compress: {len(r.todo):,} to process, {r.skipped:,} already compressed (skipped)")
    if args.dry_run:
        for f in r.todo[:20]:
            print(f"  [would] {_human(f.stat().st_size):>9}  {f.name}")
    elif r.rows:
        print(f"  {_human(r.bytes_in)} -> {_human(r.bytes_out)}")


def _run_hash(conn, paths, args) -> None:
    from studyapp.prep.hashing import hash_incoming

    r = hash_incoming(conn, paths, _incoming_folder(paths, args.corpus), args.corpus, dry_run=args.dry_run)
    verb = "would rename" if args.dry_run else "renamed"
    print(f"hash: {verb} {len(r.renamed):,}, byte-identical duplicates {len(r.duplicates):,}, skipped {len(r.skipped):,}")
    for name, reason in r.skipped:
        print(f"  [skipped] {name}: {reason}")


def cmd_dedupe(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        _run_dedupe(conn, paths, args)
    finally:
        conn.close()
    return 0


def cmd_sweep(args) -> int:
    from studyapp.prep.dedupe import sweep

    conn = db.connect(load_paths().db)
    try:
        groups = sweep(conn)
        meta = {d: (k, t) for d, k, t in conn.execute("SELECT doc_id, kind, title FROM documents")}
    finally:
        conn.close()
    extra = sum(len(g.others) for g in groups)
    print(f"{len(groups):,} item(s) held more than once in the library ({extra:,} extra copies). Report only.")
    for g in groups[: args.show]:
        kind, title = meta.get(g.keeper, ("?", None))
        print(f"\n  [{g.tier}] {KIND_TAG.get(kind, kind)}: {title or '(no name)'}")
        print(f"    keep  {g.keeper}")
        for other in g.others:
            print(f"    extra {other}  {meta.get(other, ('', ''))[1] or ''}")
    return 0


def cmd_compress(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        _run_compress(conn, paths, args)
    finally:
        conn.close()
    return 0


def cmd_hash(args) -> int:
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        _run_hash(conn, paths, args)
    finally:
        conn.close()
    return 0


def cmd_add(args) -> int:
    """New downloads, end to end: retractions -> dedupe -> compress -> hash -> ingest -> enrich -> vectors."""
    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        print("[1/7] retractions"); _run_retractions(conn, paths, args)
        print("[2/7] dedupe");      _run_dedupe(conn, paths, args)
        print("[3/7] compress");    _run_compress(conn, paths, args)
        print("[4/7] hash");        _run_hash(conn, paths, args)
        if args.dry_run:
            print("--dry-run: stopping before ingest; nothing was changed (Crossref answers are cached)")
            return 0
        print("[5/7] ingest")
        args.force, args.limit, args.batch = False, None, 8
        (_ingest_articles if args.corpus == "articles" else _ingest_books)(conn, paths, args)
        if args.corpus == "articles":
            from studyapp.ingest.titles import fill_article_titles
            r = fill_article_titles(conn, paths)
            if r.completed or r.disagree or r.no_metadata:
                print(f"  full titles from PDF metadata: {len(r.completed):,} "
                      f"({r.no_metadata + len(r.disagree):,} keep their download name)")
        print("[6/7] enrich")
        _run_enrich(conn, args)
    finally:
        conn.close()
    print("[7/7] vectors")
    return cmd_vectors(argparse.Namespace(jobs=args.jobs, force=False))


def cmd_import_legacy(args) -> int:
    """legacy/ -> the database, so the folder can be deleted: the V2/V3
    compression ledgers (or `compress --library` would compress those files a
    second time), V2's Wikipedia topics (read by every `define`), V2's labelled
    fuel-cell books (`eval --books`) and V3's article name map. The only code
    that reads legacy/; idempotent."""
    from studyapp.index.evaluate import import_fuel_cell_books
    from studyapp.ingest.names import import_article_names
    from studyapp.prep.compress import IMPORT_STAGE, import_legacy_logs
    from studyapp.vocab.wikipedia import import_topics

    paths = load_paths()
    conn = db.connect(paths.db)
    try:
        before = db.get_fingerprint(conn, IMPORT_STAGE)
        rows = import_legacy_logs(conn, paths)
        n_log = conn.execute("SELECT count(*) FROM compression_log").fetchone()[0]
        print(f"compression ledgers: {rows:,} rows imported" if rows else
              f"compression ledgers: {'already imported' if before else 'none found'} ({n_log:,} rows in compression_log)")
        topics_dir = paths.legacy_file("wiki_topics")
        changed = import_topics(conn, topics_dir) if topics_dir else 0
        books = import_fuel_cell_books(conn, paths.legacy_file("fuel-cell-books-hash-to-title.tsv"))
        names = import_article_names(conn, paths.legacy_file("article_hashes.json"))
        conn.commit()
        count = lambda table: conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: E731
        print(f"Wikipedia topics: {changed:,} imported or updated ({count('wiki_topics'):,} in the database)")
        print(f"labelled fuel-cell books (eval --books): {books:,} imported or updated "
              f"({count('fuel_cell_books'):,} in the database)")
        print(f"article download names: {names:,} added "
              f"({conn.execute('SELECT count(DISTINCT doc_id) FROM file_names WHERE source = ?', ('articles',)).fetchone()[0]:,}"
              f" articles named in the database)")
        print("legacy/ is no longer read by anything else: it can be deleted once this has run")
    finally:
        conn.close()
    return 0


def cmd_stats(args) -> int:
    conn = db.connect(load_paths().db)
    try:
        _print_counts(conn)
    finally:
        conn.close()
    return 0


# Stages that write for minutes or move files: one at a time (studyapp/runlock.py).
# Read-only commands and the owner's one-row writes (meta, review accept/reject)
# stay usable while one runs; SQLite's busy timeout covers those.
LOCKED_COMMANDS = frozenset({
    "add", "dedupe", "compress", "hash", "ingest", "enrich", "vectors", "titles", "sweep",
    "vocab", "profiles", "define", "tag", "related", "eval", "fts", "export", "prompts", "reports", "crossref",
    "synth", "import-legacy", "retracted",
})


def main(argv: list[str] | None = None) -> int:
    # Titles and reference text carry characters a Windows console code page
    # can't encode (zero-width spaces, Greek, CJK): replace them, don't crash.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")
    parser = argparse.ArgumentParser(prog="studyapp")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("ingest", help="extract text into the corpus")
    p.add_argument("source", choices=["articles", "books"],
                   help="articles: PDFs in ARTICLES_DIR; books: PDFs in BOOKS_DIR and "
                        "BOOK_ARCHIVE_DIR (both page by page)")
    p.add_argument("--force", action="store_true", help="redo every document, even if unchanged")
    p.add_argument("--jobs", type=int, default=0, help="extraction processes (default: CPUs - 1)")
    p.add_argument("--batch", type=int, default=100,
                   help="files in flight at once (default: 100); each file is committed when done")
    p.add_argument("--limit", type=int, default=None, help="only the first N PDFs (for a trial run)")
    p.set_defaults(func=cmd_ingest)

    p = sub.add_parser("vectors", help="tokenize new/changed documents and rebuild the TF-IDF index")
    p.add_argument("--jobs", type=int, default=0, help="tokenizer processes (default: CPUs - 1)")
    p.add_argument("--force", action="store_true", help="rebuild the index even if it looks current")
    p.set_defaults(func=cmd_vectors)

    p = sub.add_parser("query", help="rank books and articles against a free-text prompt")
    p.add_argument("prompt_file", nargs="?", type=Path, default=REPO_DIR / "examples" / "PROMPT.txt",
                   help="file holding the prompt; # lines are ignored (default: examples/PROMPT.txt)")
    p.add_argument("--top", type=int, default=20, help="show the top N results (default: 20)")
    p.add_argument("--all", action="store_true", help="show every matching document")
    p.add_argument("--kind", choices=["book", "article"], help="only books or only articles")
    p.add_argument("--explain", action="store_true", help="show the stems each result matched on")
    p.add_argument("--year-from", type=int, help="only articles from this year on (needs `enrich`)")
    p.add_argument("--year-to", type=int, help="only articles up to this year")
    p.add_argument("--journal", help="only articles whose journal name or code contains this text")
    p.add_argument("--no-passages", action="store_true", help="skip locating the best page in each hit")
    p.set_defaults(func=cmd_query)

    p = sub.add_parser("enrich", help="parse article metadata and the DOIs every document cites")
    p.add_argument("--force", action="store_true", help="re-parse every document")
    p.set_defaults(func=cmd_enrich)

    p = sub.add_parser("vocab", help="build the concept vocabulary from article keywords (M1)")
    p.add_argument("--force", action="store_true", help="rebuild even if the inputs are unchanged")
    p.set_defaults(func=cmd_vocab)

    p = sub.add_parser("profiles", help="concept profiles and Wikipedia concepts, what `tag` needs (M2, ~3 min)")
    p.add_argument("--force", action="store_true", help="rebuild even if the vocabulary, index and topics are unchanged")
    p.set_defaults(func=cmd_profiles)

    p = sub.add_parser("define", help="mined definitions and Wikipedia leads (M2, ~25 min; runs `profiles` first)")
    p.add_argument("--force", action="store_true", help="redo the definitions even if the profiles are unchanged")
    p.add_argument("--offline", action="store_true", help="don't ask Wikipedia (cached pages and wiki_topics still used)")
    p.add_argument("--jobs", type=int, default=4, help="worker processes scanning pages")
    p.set_defaults(func=cmd_define)

    p = sub.add_parser("concept", help="show a concept: definitions, labels, broader/narrower/related, top books and articles")
    p.add_argument("label", help="any label or acronym of the concept, e.g. PEMFC")
    p.add_argument("--show", type=int, default=10, help="how many narrower concepts, books and articles to list")
    p.set_defaults(func=cmd_concept)

    p = sub.add_parser("titles", help="titles from the PDF itself: full article titles, and documents with no name")
    p.add_argument("--dry-run", action="store_true", help="list the titles, store nothing")
    p.add_argument("--force", action="store_true", help="re-read every article's metadata title")
    p.add_argument("--show", type=int, default=20, help="how many to list (default: 20)")
    p.set_defaults(func=cmd_titles)

    p = sub.add_parser("tag", help="tag every chunk with concepts and roll them up per document (M3)")
    p.add_argument("--force", action="store_true", help="retag every document")
    p.add_argument("--jobs", type=int, default=4, help="worker processes")
    p.set_defaults(func=cmd_tag)

    p = sub.add_parser("related", help="score and store every document's recommendation candidates (M4; ~5 min)")
    p.add_argument("--force", action="store_true", help="rebuild even if nothing changed")
    p.set_defaults(func=cmd_related)

    p = sub.add_parser("eval", help="measure the tagger: article hold-out (P@5, R@10) or the fuel-cell book check")
    p.add_argument("--share", type=float, default=0.2, help="share of articles hidden")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--grid", action="store_true", help="also try a grid of alpha / tau / gamma")
    p.add_argument("--books", action="store_true", help="check V2's hand-labelled fuel-cell books instead (after `tag`)")
    p.add_argument("--jobs", type=int, default=4)
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("tags", help="a document's concept tags, where each starts")
    p.add_argument("doc", help="file hash (or a unique prefix of it), or a DOI")
    p.add_argument("--top", type=int, default=20)
    p.set_defaults(func=cmd_tags)

    p = sub.add_parser("review", help="tags worth a look; or accept/reject one (kept across rebuilds)")
    p.add_argument("verdict", nargs="?", choices=["accept", "reject"])
    p.add_argument("doc", nargs="?", help="file hash or prefix")
    p.add_argument("concept", nargs="?", help="concept label or acronym")
    p.add_argument("--top", type=int, default=50)
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("prompts", help="reading lists for the prompts in the vault (notes/prompts/prompts), tuned by your ticks")
    p.add_argument("--vault", type=Path, help="vault folder (default: <STUDYAPP_ROOT>/notes)")
    p.add_argument("--top", type=int, default=30, help="books and articles listed per prompt, each (default: 30)")
    p.add_argument("--no-passages", action="store_true", help="skip locating the best page of each entry")
    p.add_argument("--eval", action="store_true", help="measure the ranking on your judgements, against V2/V3; writes nothing")
    p.add_argument("--grid", action="store_true", help="with --eval: search the ranking parameters on your judgements")
    p.add_argument("--import-baseline", type=Path, metavar="DIR", help="store the V2/V3 results in DIR (*_output.txt, *_articles.txt)")
    p.add_argument("--import-list", nargs=2, metavar=("PROMPT", "FILE"), help="store a curated reading list's entries as relevant")
    p.set_defaults(func=cmd_prompts)

    p = sub.add_parser("cite", help="what a document cites and what cites it, within the library")
    p.add_argument("doc", help="file hash (or a unique prefix of it), or a DOI")
    p.set_defaults(func=cmd_cite)

    p = sub.add_parser("missing", help="papers your documents cite most that the library doesn't have")
    p.add_argument("--min", type=int, default=5, help="cited by at least N documents (default: 5)")
    p.add_argument("--top", type=int, default=50, help="list the top N (default: 50)")
    p.add_argument("--csv", type=Path, help="write every match to this CSV file instead")
    p.set_defaults(func=cmd_missing)

    p = sub.add_parser("coverage", help="where the library is thin: concepts with high demand and few substantive sources")
    p.add_argument("--top", type=int, default=30, help="list the N thinnest (default: 30)")
    p.add_argument("--flag", choices=["wiki-only", "no-definition", "no-book", "few-sources"],
                   help="only concepts with this flag")
    p.add_argument("--csv", type=Path, help="write every active concept to this CSV file instead")
    p.set_defaults(func=cmd_coverage)

    p = sub.add_parser("crossref", help="look up the papers you cite but lack on Crossref: title, venue, authors (cached)")
    p.add_argument("--min", type=int, default=5, help="papers cited by at least N documents (default: 5)")
    p.add_argument("--force", action="store_true", help="ask again for DOIs already cached")
    p.add_argument("--offline", action="store_true",
                   help="ask nothing; still learn DOIs from what is cached (for the pipeline's --offline)")
    p.set_defaults(func=cmd_crossref)

    p = sub.add_parser("acquisitions", help="papers to get next: cited most by your documents, core topics first")
    p.add_argument("--min", type=int, default=5, help="cited by at least N documents (default: 5)")
    p.add_argument("--top", type=int, default=30, help="list the top N (default: 30)")
    p.add_argument("--csv", type=Path, help="write every paper to this CSV file instead")
    p.set_defaults(func=cmd_acquisitions)

    p = sub.add_parser("trends", help="concepts rising, falling and new in the articles you collect, by half-year")
    p.add_argument("--concept", help="one concept's half-years (any label or acronym)")
    p.add_argument("--list", choices=["rising", "falling", "new", "steady", "sparse"], help="only this list")
    p.add_argument("--top", type=int, default=20, help="concepts per list (default: 20)")
    p.add_argument("--csv", type=Path, help="write every concept's articles per half-year to this CSV file")
    p.set_defaults(func=cmd_trends)

    p = sub.add_parser("queue", help="what to learn next: the concepts you haven't ticked, with a book and an article")
    p.add_argument("--top", type=int, default=20, help="list the top N (default: 20)")
    p.add_argument("--vault", type=Path, help="vault with reports/queue.md, whose ticks apply (default: <STUDYAPP_ROOT>/notes)")
    p.set_defaults(func=cmd_queue)

    p = sub.add_parser("flashcards", help="Anki cards for the concepts with a definition from your library (data/anki.txt)")
    p.add_argument("--out", type=Path, help="the file to write (default: data/anki.txt, next to the database)")
    p.add_argument("--vault", type=Path, help="vault with reports/queue.md, whose ticks apply (default: <STUDYAPP_ROOT>/notes)")
    p.set_defaults(func=cmd_flashcards)

    p = sub.add_parser("dossier", help="a note of what has been done on a concept: quotes from your articles' "
                                       "abstracts with citations, by setting (notes/dossiers)")
    p.add_argument("concept", help="concept label or acronym")
    p.add_argument("--per", type=int, default=15, help="newest articles quoted per setting (default: 15)")
    p.add_argument("--settings", type=int, default=8, help="settings shown; the rest go under Other settings (default: 8)")
    p.add_argument("--vault", type=Path, help="vault folder (default: <STUDYAPP_ROOT>/notes)")
    p.set_defaults(func=cmd_dossier)

    p = sub.add_parser("synth", help="evidence for a question: quotes with their pages, by theme, with trade-offs, gaps and ideas "
                                     "(notes/syntheses/evidence)")
    p.add_argument("question", nargs="?", help="the question, in quotes")
    p.add_argument("--about", help="the concept the question takes for granted (\"model predictive control\")")
    p.add_argument("--also", help="other words for what is asked (\"fatigue, ageing, durability\")")
    p.add_argument("--no-nli", action="store_true", help="don't use the entailment model")
    p.add_argument("--no-ideas", action="store_true", help="leave out the ideas section")
    p.add_argument("--eval", action="store_true", help="how many articles of your own synthesis notes the search finds")
    p.add_argument("--get-models", action="store_true", help="download the entailment model once (253 MB, from Hugging Face)")
    p.add_argument("--vault", type=Path, help="vault folder (default: <STUDYAPP_ROOT>/notes)")
    p.set_defaults(func=cmd_synth)

    p = sub.add_parser("ideas", help="connections your articles never make: concepts that share neighbours but no article")
    p.add_argument("concept", nargs="*", help="a concept; with a second one, what bridges the two")
    p.add_argument("--top", type=int, default=10, help="how many (default: 10)")
    p.add_argument("--quotes", action="store_true", help="a sentence for each half of the connection (slower)")
    p.add_argument("--eval", action="store_true", help="time split: do the scores find links that appeared later?")
    p.add_argument("--year", type=int, default=2026, help="with --eval: links first made in this year (default: 2026)")
    p.set_defaults(func=cmd_ideas)

    p = sub.add_parser("reports", help="write the report notes into the vault (notes/reports: coverage, acquisitions, "
                                       "trends, reading queue); store the queue's ticks")
    p.add_argument("--vault", type=Path, help="vault folder (default: <STUDYAPP_ROOT>/notes)")
    p.add_argument("--min", type=int, default=5, help="acquisitions: papers cited by at least N documents (default: 5)")
    p.set_defaults(func=cmd_reports)

    p = sub.add_parser("fts", help="index chunk text for full-text search (M4; incremental)")
    p.add_argument("--force", action="store_true", help="rebuild the whole index")
    p.set_defaults(func=cmd_fts)

    p = sub.add_parser("search", help="full-text search: exact words and phrases, best page per document")
    p.add_argument("words", nargs="+", help='words (all required); a quoted group is a phrase ("cathode flooding"); or FTS5 syntax (OR, NOT, NEAR, pem*)')
    p.add_argument("--top", type=int, default=20)
    p.add_argument("--kind", choices=["book", "article"])
    p.add_argument("--concept", help="only passages tagged with this concept (label or acronym)")
    p.add_argument("--year-from", type=int, help="only articles from this year on")
    p.add_argument("--year-to", type=int, help="only articles up to this year")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("recommend", help="documents to read next, from one you have (stored by `studyapp related`)")
    p.add_argument("doc", help="file hash (or a unique prefix of it), or a DOI")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--kind", choices=["book", "article"])
    p.add_argument("--include-read", action="store_true", help="also documents marked read (`studyapp meta`)")
    p.set_defaults(func=cmd_recommend)

    p = sub.add_parser("meta", help="your reading status, rating and note for a document (never rebuilt)")
    p.add_argument("doc", help="file hash (or a unique prefix of it), or a DOI")
    p.add_argument("--status", choices=["unread", "reading", "read"])
    p.add_argument("--rating", type=int, help="1-5; recommendations favour higher-rated documents")
    p.add_argument("--note", help="a short note")
    p.add_argument("--doi", help="a DOI the PDF doesn't show (kept across re-extraction); none: this document has "
                                 "no DOI, or undo a wrong match; reset: back to page 1's")
    p.add_argument("--title", help="the document's title, when its download name is cut, mistyped or wrong (kept "
                                   "by every rebuild); reset: back to the name's")
    p.set_defaults(func=cmd_meta)

    p = sub.add_parser("export", help="write an Obsidian vault: concept, book and article notes (M4)")
    p.add_argument("--out", type=Path, help="vault folder (default: <STUDYAPP_ROOT>/notes)")
    p.add_argument("--no-articles", action="store_true", help="books and concepts only")
    p.add_argument("--related", type=int, default=0, help="add N recommended documents to each note (from `studyapp related`)")
    p.add_argument("--prune", action="store_true", help="delete notes no longer generated that you didn't write in")
    p.set_defaults(func=cmd_export)

    corpus_help = "which library's new downloads: articles/ or books/"

    p = sub.add_parser("dedupe", help="delete incoming PDFs that are already in the library (name recorded first)")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--dry-run", action="store_true", help="report only, change nothing")
    p.add_argument("--threshold", type=float, default=0.95, help="Jaccard threshold for the fuzzy tier")
    p.set_defaults(func=cmd_dedupe)

    p = sub.add_parser("sweep", help="report items held more than once in the library (same text or DOI)")
    p.add_argument("--show", type=int, default=30, help="how many groups to list (default: 30)")
    p.set_defaults(func=cmd_sweep)

    p = sub.add_parser("compress", help="compress PDFs in place with Ghostscript (verified, never twice)")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--preset", default="ebook", choices=["screen", "ebook", "printer", "prepress"])
    p.add_argument("--jobs", type=int, default=0, help="parallel Ghostscript processes (default: CPUs - 2)")
    p.add_argument("--library", action="store_true",
                   help="also compress hash-named library files never compressed before (books: incl. the archive)")
    p.add_argument("--limit", type=int, default=None, help="at most N files (largest first)")
    p.add_argument("--force", action="store_true", help="ignore the log (lossy: images degrade each pass)")
    p.add_argument("--dry-run", action="store_true", help="list what would be compressed")
    p.set_defaults(func=cmd_compress)

    p = sub.add_parser("hash", help="rename incoming PDFs to <sha256>.pdf, recording their names")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--dry-run", action="store_true")
    p.set_defaults(func=cmd_hash)

    p = sub.add_parser("add", help="new downloads end to end: retractions, dedupe, compress, hash, ingest, enrich, vectors")
    p.add_argument("corpus", choices=["articles", "books"], help=corpus_help)
    p.add_argument("--preset", default="ebook", choices=["screen", "ebook", "printer", "prepress"])
    p.add_argument("--jobs", type=int, default=0, help="worker processes")
    p.add_argument("--dry-run", action="store_true", help="screen, list compression and renames; change nothing")
    p.add_argument("--offline", action="store_true", help="don't ask Crossref about retractions (cached answers still used)")
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("retracted", help="remove retracted papers from the library and delete retracted new downloads")
    p.add_argument("corpus", nargs="?", default="articles", choices=["articles", "books"],
                   help="whose new downloads to screen (default: articles); the library check covers both")
    p.add_argument("--dry-run", action="store_true", help="list what would be removed; change nothing")
    p.add_argument("--offline", action="store_true", help="don't ask Crossref (cached answers still used)")
    p.add_argument("--force", action="store_true", help="ask Crossref about every library DOI again, and reread every first page")
    p.add_argument("--jobs", type=int, default=0, help="worker processes for the vectors rebuild")
    p.set_defaults(func=cmd_retracted)

    p = sub.add_parser("import-legacy", help="copy the compression ledgers and Wikipedia topics from legacy/ into the database")
    p.set_defaults(func=cmd_import_legacy)

    p = sub.add_parser("stats", help="print corpus counts")
    p.set_defaults(func=cmd_stats)

    args = parser.parse_args(argv)
    from studyapp.runlock import Busy, stage_lock
    from studyapp.use.query import IndexIncomplete
    from studyapp.use.recommend import NoRecommendations
    from studyapp.vocab.define import NoTopics
    try:
        if args.command in LOCKED_COMMANDS:
            words = sys.argv[1:] if argv is None else argv
            with stage_lock(load_paths().db, " ".join(words)):
                return args.func(args)
        return args.func(args)
    except (IndexIncomplete, NoTopics, NoRecommendations, Busy) as e:     # the message says what to do
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
