"""Copy what V4 still needs out of V2 and V3, so both can be deleted.

    python scripts/preserve_legacy.py [--dry-run]

Copies into legacy/ (git-ignored: Wikipedia text and personal ledgers):
  wiki_topics/                 V2, 2,025 Wikipedia article texts   (M2 fallback)
  fuel-cell-books-hash-to-title.tsv   V2, hand-labelled books      (M3 evaluation)
  article_hashes.json          V3 article name map (also imported into file_names)
  ledgers/                     V2/V3 compression, rename and batch-move logs
  v2_raw_text/<sha>.txt        V2 text of books with no PDF in books/ or the archive,
                               or whose PDF failed to extract (bootstrap fallback)
  PROMPT.v3.txt                V3's last prompt

Idempotent: a file already copied with the same size is skipped. Run it again
with --include-failed after the book extraction finishes, so books whose PDF
failed to extract also get their fallback text.
"""
from __future__ import annotations

import argparse
import shutil
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from studyapp.config import load_paths  # noqa: E402


def _copy(src: Path, dst: Path, dry_run: bool) -> int:
    if not src.is_file():
        print(f"  missing  {src}")
        return 0
    if dst.is_file() and dst.stat().st_size == src.stat().st_size:
        return 0
    if not dry_run:
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--include-failed", action="store_true",
                    help="also copy V2 text for books whose PDF has no extracted text "
                         "(use once `studyapp ingest books` has finished)")
    args = ap.parse_args()

    p = load_paths()
    out = p.legacy_dir
    v2, v3 = p.v2_dir, p.v3_dir
    jobs: list[tuple[Path, Path]] = [
        (v2 / "prompts" / "fuel-cell-books-hash-to-title.tsv", out / "fuel-cell-books-hash-to-title.tsv"),
        (v3 / "data" / "article_hashes.json", out / "article_hashes.json"),
        (v3 / "PROMPT.txt", out / "PROMPT.v3.txt"),
        (v2 / "data" / "compression_log.csv", out / "ledgers" / "v2_compression_log.csv"),
        (v2 / "data" / "pdf_batch_moves.csv", out / "ledgers" / "v2_pdf_batch_moves.csv"),
        (v2 / "data" / "pdf_batch_state.json", out / "ledgers" / "v2_pdf_batch_state.json"),
        (v3 / "data" / "article_compression_log.csv", out / "ledgers" / "v3_article_compression_log.csv"),
        (v3 / "data" / "article_renames.csv", out / "ledgers" / "v3_article_renames.csv"),
    ]
    wiki = v2 / "wiki_topics"
    jobs += [(f, out / "wiki_topics" / f.name) for f in sorted(wiki.glob("*.txt"))]

    # Books whose text only V2 has: no PDF in either book folder, or the PDF
    # failed to extract (no 'pdf' row once extraction has run over it).
    raw = v2 / "data" / "raw_text"
    pdf_stems = {f.stem.lower() for d in (p.books_dir, p.book_archive_dir) if d and d.is_dir() for f in d.glob("*.pdf")}
    extracted: set[str] = set()
    if p.db.is_file():
        conn = sqlite3.connect(f"file:{p.db.as_posix()}?mode=ro", uri=True)
        extracted = {r[0] for r in conn.execute("SELECT doc_id FROM documents WHERE text_source = 'pdf'")}
        conn.close()
    fallback = [f for f in sorted(raw.glob("*.txt"))
                if f.stem not in pdf_stems or (args.include_failed and f.stem not in extracted)]
    jobs += [(f, out / "v2_raw_text" / f.name) for f in fallback]

    copied = sum(_copy(src, dst, args.dry_run) for src, dst in jobs)
    print(f"{len(jobs):,} files checked, {copied:,} {'would be ' if args.dry_run else ''}copied -> {out}")
    print(f"  wiki topics: {len(list(wiki.glob('*.txt'))):,}; fallback book texts: {len(fallback):,}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
