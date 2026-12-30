# Idea synthesis: evidence for a question, as quotes by theme (design, 2026-12-29)

Approved by the owner 2026-12-29. Source: `docs/Automated idea synthesis pipeline.md`.

## Context

`docs/Automated idea synthesis pipeline.md` describes nine stages that turn a question into an attributed synthesis with candidate ideas. The owner writes such syntheses by hand today (`../notes/syntheses/`: two MPC question notes). Goal: `studyapp synth "<question>"` produces the evidence for one, with every quote traceable to a page.

**Owner's decisions (2026-12-29)**
- **No writer.** The note holds verbatim quotes grouped by theme; the owner writes the prose. Fully local.
- **Answering a question comes first.** Ideas are the closing section.

**Facts found while planning**
- Laptop: i5-1235U, 16 GB RAM, no NVIDIA GPU found. The source document assumes a 12–16 GB GPU for generation; not needed now.
- Library: 16,692 articles, 10,404 books, 1.48 M chunks, 6,021 active concepts, schema v23.
- Discovery test: links from 8,382 articles before 2026, new keyword pairs in 2026 as the truth (base rate 0.15%):

| Score | P@100 | P@1000 | AP |
|---|---|---|---|
| Popularity only | 0.31 | 0.160 | 0.030 |
| Adamic–Adar | 0.32 | 0.169 | 0.035 |
| Resource allocation | 0.27 | 0.141 | 0.026 |
| NPMI sum | 0.05 | 0.048 | 0.013 |

  So the document's NPMI default is rejected, and popularity is the baseline to beat. Top pairs (*MPC ~ fuel cell*) were known topics that merely share no keyword list, so novelty must be checked in the text.

## What the owner sees

```
studyapp synth "Which control strategy buys the most component life?"
  -> notes/syntheses/evidence/<Question>.md

# Which control strategy buys the most component life?
How it was read: sub-queries, concepts, documents, publication years of the evidence
## At a glance      paper | year | setting | finding (quote, p. N)
## Theme: <label>   - [ ] "quote" — title, journal, year, p. N · note link
## Where they agree / disagree     two quotes side by side, and why they were paired
## Gaps             parts of the question with little or no evidence
## Ideas to check   - [ ] A ~ C via B1, B2, with a quote for each half
<!-- marker: owner text below is kept -->
```

Ticks: `[x]` keep, `[-]` drop. They are stored before each rewrite; a dropped quote or idea doesn't return.

## Approach

New package `studyapp/synth/`, computed **on demand for one question** (a few hundred claims), not for the whole library. Alternatives rejected: library-wide claim extraction (NLI over 1.48 M chunks is out of reach on this CPU, and goes stale with every `add`); extending `dossier.py` (concept-based, abstracts only).

| Stage | Module | Method | Reuses |
|---|---|---|---|
| 1 Decompose | `question.py` | Original question always kept; split on "vs", "effect of X on Y", "both … and"; concepts found in it, plus broader/narrower; ≤ 5 sub-queries | `tagger.load_lexicon`, `concept_relations` |
| 2 Retrieve | `evidence.py` | Each sub-query through full-text search (relaxed to OR when all-words finds little), TF-IDF and concept tags; one round of citation and `doc_related` neighbours; reciprocal-rank fusion; chunk re-scoring; MMR (λ 0.3 for breadth); stop when a round adds few new relevant chunks | `search.fts_query`, `query.rank`, `passages`, `concepts.concept_documents`, `doc_related` |
| 3 Claims | `claims.py` | Sentence filter: contribution, finding and number cues up; hedges, background, references and title block down. Verbatim span with `doc_id`, page, `char_start/end` | `dossier.CONTRIB_RE/FINDING_RE`, `passages._sentences`, `is_reference_text` |
| 4 Themes | `themes.py` | Average-linkage clustering (scipy) on claim TF-IDF + shared concepts; c-TF-IDF labels; LexRank picks lead quotes, MMR (λ 0.7) removes repeats | index `idf`, `chunk_concepts` |
| 5 Agree / conflict / gap | `relations.py`, `nli.py` | Only same-theme pairs from different papers with word overlap. Rules first (negation, opposite direction words, numbers as ranges), then NLI both ways. Gaps: sub-queries and concepts with few claims, plus coverage flags | `coverage` flags |
| 6 + 8 Ideas | `discover.py` | Two-hop A–B–C on keyword co-occurrence; hubs capped; broader/narrower and same-label pairs excluded; **novelty checked against chunk co-tags and full text**. Plausibility and novelty shown separately with bridges and quotes | `doc_keywords`, `chunk_concepts`, `citations` |
| 7 + 9 Note | `note.py` | Composition by selection only; ticks read back | `export_reports._put`, `export_obsidian` names, `MARKER` |

**NLI:** `cross-encoder/nli-deberta-v3-base`, `onnx/model_quint8_avx2.onnx` (244 MB), run with `onnxruntime` + `tokenizers` (no PyTorch), as an optional `[synth]` extra in `pyproject.toml` and `env.yml`. `studyapp synth --get-models` downloads it once to `data/models/` at a pinned revision, checked by hash. Without it `synth` still works on the rules alone and the note says so. Label order is read from the model's config.

**Differences from the source document**
- Not built, because nothing is generated: LLM atomizer, NLI gate on written sentences, repair loop, ALCE/FActScore/RAGAS. A verbatim check on every quote replaces them.
- Clustering replaces NMF/Leiden/BERTopic: a few hundred short claims, no new dependency.
- Reranker: tried once on the gold set below, kept only if recall improves. Neural embeddings and GraphRAG: left out, as the document itself advises.
- Pairs are called *possible* agreement or conflict: general NLI models are not trained on engineering papers.

## Storage: schema v24 (`studyapp/db.py`)

- `synth_questions` (key, question, settings, built_at) and `synth_claims` (question key, claim no., doc_id, page, char span, text, theme): machine data, replaced per run; this is the provenance table.
- `synth_judgments` (question key, doc_id, quote hash, verdict, at) and `idea_review` (concept pair, verdict, at): **owner data**, never rewritten by a rebuild, no foreign keys. Quote hash, not chunk id, so re-extraction doesn't lose a verdict.

## Commands (`studyapp/cli.py`)

- `synth "<question>" [--top N] [--no-nli] [--no-ideas] [--vault DIR]`, `synth --eval`, `synth --get-models`
- `ideas <concept> [<concept>]`: open or closed discovery in the terminal, read-only; `ideas --eval`: the time split
- `synth` writes, so it joins `LOCKED_COMMANDS`. Not a pipeline stage: it runs per question.

## Build order (branch `synth`, test-first, one commit per step)

1. Save this design as `docs/superpowers/specs/2026-12-29-idea-synthesis-design.md`; delete the leftover probe script in the temp folder.
2. Stages 1–2 plus `synth --eval`. **Gold set:** articles linked from the two MPC syntheses, with their `question:` as input. Report recall of those articles in the evidence pool, against plain `query` as baseline. Tune retrieval here before going on.
3. Stage 3, schema v24, the verbatim check.
4. Stages 4 and 7/9: themes and a first usable note. Read both MPC notes by eye.
5. Stage 5 rules, then NLI. Hand-check about 30 pairs, record precision, set the thresholds from them. Time a real question.
6. Stages 6/8 and `ideas --eval`: popularity baseline always printed, plus a comparison among pairs of equal popularity, which shows what the graph itself adds. Test citation paths as a second signal; keep only if it helps. If nothing beats popularity, the note says so.
7. Reranker trial; keep or drop.
8. Docs: `usage.md`, `README.md` command table, `architecture.md`, `findings.md` (measurements, including the discovery table above), `CLAUDE.md` status row and schema version.

## Verification

- New tests on small synthetic libraries (style of `tests/test_dossier.py`): `test_synth_question`, `_evidence`, `_claims`, `_themes`, `_relations`, `_discover`, `_note`. NLI is faked in tests; one real-model test skips when the model is absent.
- Invariants tested: every quote equals its stored span and page; owner text and ticks survive a rerun; a dropped quote or idea stays out; an owner's file at the same path is never overwritten; an unchanged rerun rewrites nothing.
- Migration v23 → v24 tested on a temporary database first. The real one has owner data in it: confirm a recent backup with the owner before migrating it.
- Full test suite, split into independent groups run in parallel, with the conda env activated (calling its `python.exe` directly breaks numpy's DLL loading on this machine).
- End to end: both MPC questions and one PEMFC degradation question; open the notes, follow links, check 10 quotes against their PDF pages.

## Known limits

- The gold set is two notes on one topic: enough to catch bad retrieval, not to prove good retrieval in general.
- The time split reflects what the owner collected, and its vocabulary was built from all years, so it slightly flatters every score.
- Two-column PDFs and broken hyphens will spoil some quotes; they stay verbatim.

## What changed while building (2026-12-29)

The numbers are in [findings](../../findings.md#synthesis-and-idea-discovery).

- **Dropped after measuring:** sub-queries from broader/narrower concepts, the reranker, the negation and differing-figures rules, citation paths and a "surprise" score for ideas.
- **Added:** abstracts as a search channel, feedback from the first results, and a section of trade-offs the authors state themselves, which proved more useful than detected conflicts.
- **Changed:** themes use SVD + Ward instead of average linkage; the 80 articles and 15 books read are a fixed pool, and neighbour rounds stop when one changes under 5% of it; gaps don't use the coverage flags; the note's options are `--about` and `--also` instead of `--top`.
- **Ideas** beat popularity only slightly, so the note calls them leads and shows how many passages already name both.
