# Findings

What building V4 on the real library taught us: facts about the data, and why some of the code
looks the way it does. Read the section for the area you're changing before you change it.
Code review findings are logged separately in [code-reviews.md](code-reviews.md).

- [Origins: facts about V2 and V3](#origins-facts-about-v2-and-v3)
- [Data, DOIs and citations](#data-dois-and-citations)
- [Vocabulary and definitions](#vocabulary-and-definitions)
- [Tagging and evaluation](#tagging-and-evaluation)
- [Ranking](#ranking)
- [Synthesis and idea discovery](#synthesis-and-idea-discovery)
- [Performance and robustness](#performance-and-robustness)

## Origins: facts about V2 and V3

Checked on 2026-12-04, read-only, before V2 and V3 were deleted. They explain choices in the vocabulary
and the tests.

- **The tokenizers matched.** V3's `tokenize` (`src/modules/word_freq.py:24`) is a cleaned-up port of
  V2's `clean_text` (`src/modules/word_freq.py:130`): NLTK Porter stemmer, English stopwords, `isalpha`
  and a repeated-character filter. V4 ported V3's version and added V2's `banned_word` set (line 71). Its
  output is frozen in `tests/golden/`.
- **V3's keyword vocabulary.** `article_tags` with `source='intrinsic'` had 29,941 distinct tags.
  Counting labels longer than 2 characters, 4,897 appeared in ≥2 articles, 2,239 in ≥3, 973 in ≥5, 332 in
  ≥10 and 121 in ≥20. These counts are **before** merging spelling variants.
- **The variant spread behind the M1 acceptance test.** One concept appeared as `pem fuel cell` 139,
  `fuel cell` 112, `proton exchange membrane fuel cell` 107, `pemfc` 96, `pem fuel cells` 39,
  `proton exchange membrane fuel cells` 23, `polymer electrolyte membrane fuel cell` 21 and
  `proton exchange membrane fuel cell (pemfc)` 17. `fuel cell` should become **broader**, not an alias.
  Likewise `model predictive control` 396 + `model predictive control (mpc)` 53.
- **V3's keywords were re-harvested, not imported.** Its `intrinsic` rows mixed three kinds of data under
  one label: real author keywords; junk single letters (`a` 224, `b` 219, `s` 214… from the spaced-out
  "a b s t r a c t" header); and stemmed fallback words (`energi`, `model`, `system`). There was no
  reliable way to tell them apart afterwards, so V4 runs its own harvester and drops V3's Datamuse
  (`expanded`) rows.
- **Some V3 "articles" were books.** File ids starting with `sha256:` had no DOI; one was 837 pages long.
  So `kind` is decided by DOI and page count (`ingest/identity.py` `provisional_kind`), not by which folder
  a file came from. The same PDF could also be in both corpora, hence dedupe by SHA-256.
- **V2's README described semantic search that didn't exist** (no LangChain, Chroma or embedding code),
  and its `book_catalog` was stale (468 rows for 9,401 books). Nothing was planned around either.

## Data, DOIs and citations

- **Articles sharing a DOI:** 6 among the first 200 share a DOI with a different PDF. V3 keyed the second copy by `sha256:` and lost its DOI; V4 keeps it on both. Same DOI with different bytes probably means the same paper downloaded twice.
- **173 DOIs are held by two article documents** (348 documents, 2026-12-13): the same paper with different bytes, kept by dedupe because the hashes differ. They cluster: 58 of the 706 *model predictive control* articles are second copies. Anything that counts papers (the dossier, citation counts) should count one per `lower(doi)`; `studyapp sweep` reports them for removal.
- **Abstracts state the contribution and the finding in recognisable words** (2026-12-13, 10,790 abstracts): a contribution cue (*this paper proposes*, *we develop*) in 89%, a finding after it (*results show*, *it was found*, a percentage) in 66%. A percentage before the contribution is background (*buildings use 40% of energy*), so findings are looked for after it.
- **Citation DOIs wrap across lines** in PDF text. Rejoining them is needed, but only where the continuation can be part of a DOI: after a trailing `.`, a capital letter is the next reference's author (`…114274.` ⏎ `Huang, X.`). That was ~40% of naive joins and would have destroyed those citations.
- **Book typesetting breaks DOIs:** U+2010 hyphens serve both as real DOI hyphens (`978‐1‐4939…`) and as line-break hyphens (`j.heli‐` ⏎ `yon`); after a letter it's treated as a break. A DOI suffix with no digit is a stub (all 352 such DOIs with ≥3 citers were). `CITATIONS_VERSION` 3.
- **Zero-width spaces inside DOIs** (U+200B, inserted by some book publishers for line breaking) broke 65k of the 918k citations from 746 documents; regex `\s` doesn't match them. Citations strip them first (`CITATIONS_VERSION` 2). Inside words they are negligible (0.001%), so text wasn't re-extracted.
- **Reference lists win naive passage search** (they are dense with the query's terms). A chunk with ≥30 citation markers per 1,000 words is treated as references: ~99% caught, ~2.5% of body chunks flagged (400-article sample).
- **Some cited DOIs are cut short or not Crossref's** (2026-12-13, `studyapp crossref`): of the 3,854 papers cited by ≥ 5
  documents and missing, Crossref knew 3,729. Most of the other 125 are arXiv DOIs (`10.48550/…`, registered with
  DataCite, not Crossref) or DOIs cut at a line break by citation extraction (`10.1007/978-3`, `10.1002/978111`:
  book DOIs ending in an ISBN).
- **A cut DOI ranks high on the acquisition list** (2026-12-17): many different references reduce to the same
  stem, so their citers add up (`10.1007/978` SHY was "cited by 27": 27 different Springer books, #24 of 4,162).
  Two causes, seen in the text: a **soft hyphen** (U+00AD) where the DOI's own `-` was broken across lines
  (`10.1007/978` SHY ⏎ `3-030-85603-8_23`; 4,125 citations ended there), sometimes right after a real `-` or a
  U+2010 (then it is only a break: joining both gave `978--981`); and a line that **starts with the DOI's `-`**
  (`10.1007/978-3 ` ⏎ `-030-…`). Fixed in `CITATIONS_VERSION` 4: 646 documents changed, 5,329 stubs replaced by
  4,643 full DOIs. Breaks with no hyphen at all (`10.1016/j.energy.20 ` ⏎ `13.08.013`) can't be told from a
  complete DOI followed by text, so the rest are found another way: doi.org's handle API knows every registered
  DOI (Crossref's and DataCite's). Of the 103 DOIs Crossref didn't know, **65 exist nowhere** (cut stems, and
  RSC's template placeholder `10.1039/x0xx00000x`) and are left off; 38 are real (26 arXiv, EU and NIST
  reports, data sets). `responseCode` 200 means registered without a URL value, not unknown. Three DOIs with `--`
  are right: ASEE's `10.18260/1-2--36632`, and one printed so.
- **A PDF's page 1 can start with the previous article** (2026-12-17): *Machine learning: Trends, perspectives,
  and prospects* (Science) opens on the last page of *Data, privacy, and the greater good*, printed on the same
  sheet, so page-1 extraction gave it that article's DOI (`science.aac4520`) and the paper stayed on the
  acquisition list under its own (`aaa8415`). Fixed by hand (`meta --doi`), like *Greedy function approximation*
  and *The rise of graphene*, which print no DOI. *Support-Vector Networks* has two DOIs (Kluwer's original
  `10.1023/a:1022627411411`, Springer's `10.1007/bf00994018`); a document holds one, so the other stays listed,
  marked *maybe in the library*.
- **The most-cited papers are the least likely to print a DOI** (2026-12-14): of the papers the owner downloaded
  from the acquisition list, those with a page-1 DOI left it (*Deep learning*, XGBoost, LIME) and four stayed:
  Kluwer papers of 1997–2001 (*Random Forests*, *Differential Evolution*) print no DOI at all (assigned later),
  Science Advances prints it on the last pages, arXiv PDFs have none (and Crossref doesn't know arXiv DOIs).
  125 articles had no DOI. A document can also cite its own DOI when it prints it late: *Plastics* counted
  itself among its 37 citers.
- **Title matching needs whole lines** (2026-12-14, 125 DOI-less articles against the cached Crossref records):
  "the title appears in page 1" matched 13, 10 of them wrong (the book *Model predictive control* inside paper
  titles); "the title fills 1–4 whole lines near the top, and the first author is on the page" matched exactly
  the 3 right ones. On books the same rule over the first 8 pages matched mostly wrong records (Zadeh's *Fuzzy
  sets* in two fuzzy-logic books), so books get DOIs by hand. Normalize accents too: `[a-z0-9]` splits
  *Wächter* into `w chter`.
- **Retraction notices carry the retracted paper's DOI** (2026-12-17): page-1 extraction takes the first DOI,
  which in an Elsevier notice is the one in its bracketed citation (`[Renew. Energy 227 (2024) 120463]`); one
  notice's DOI was cut there (`10.1016/j.rser.20`). So a DOI recorded from a notice is not a safe key for
  refusing later downloads: `retractions` refuses by name and bytes, and by DOI only through Crossref's own
  answer. The 11 retracted documents (5 papers, 6 notices) were all caught by their download name; the 5
  papers also carry the `RETRACTED` watermark as a line of its own on page 1 or 2 (case matters: *retracted
  position*, *retracted states* occur in body text). Crossref lists retractions in `updated-by`/`update-to`,
  in the same batched `filter=doi:` query `crossref` uses.
- **Papers the owner had stayed on the acquisition list** (audit of all 4,114, 2026-12-19, after dedupe
  deleted a book downloaded twice for a listed chapter): (1) **arXiv PDFs** print no DOI, but carry a margin
  stamp `arXiv:1706.03762v7  [cs.CL]  2 Aug 2023`; only 3 library PDFs have one, 2 of them on the list
  (*Attention Is All You Need*, 37 citers; *Adam*). The version and bracketed category tell the stamp from a
  reference to a preprint. (2) **Page-1 DOIs misread**, 6 of 12,927: a trailing `#` (ASME's `@DOI:
  10.1115/1.1648308#`, 12 citers) and 5 stubs cut at a line break (`10.1016/j.mat-`, `10.14279/depo`), now
  passed over for the next DOI. Re-extracting for it would take hours, so `crossref` reads page 1 again for
  articles with no or a misread DOI, only when that DOI is in page 1's text. *Materials Today* news pages hold
  several briefs, each ending with its own DOI, so the first DOI on page 1 is a neighbour's: no rule gives
  them the right one. (3) **A cited chapter whose book is held** (3: *Digital Twin: Mitigating …* in
  *Transdisciplinary Perspectives on Complex Systems*, 2 chapters of *Artificial Intelligence in Healthcare*):
  matched by the container title, which may be the library title minus a ` - subtitle`. (4) **A title match
  on the main title alone is wrong for articles**: *Microplastics in the Marine Environment: A Review of the
  Methods …* (Hidalgo-Ruz 2012) is not *Microplastics in the marine environment* (Andrady 2011); articles now
  need their whole title, books keep the one-side subtitle rule. Conference papers (`proceedings-article`)
  match articles (LIME's NAACL DOI, the KDD version held). A document holds one DOI, so a paper with two
  (Kluwer/Springer, conference/journal) stays *maybe in the library*, listed apart and never offered a
  `meta --doi` that would swap its own DOI away. Ten cited DOIs end in `#`; parses strip it from now on.
- **A title match needs the document's own text** (2026-12-28; 28 *maybe* entries checked by hand): 4 were wrong.
  Three books are called *Artificial Intelligence in Healthcare*, none the one whose two chapters are cited (one
  only names a chapter past its front pages, so only the first 40 count); Li's *The internet of things: a
  survey* matched Atzori's; Shannon's paper is two DOIs of one title, and the library has part I only
  (`OTHER_PARTS`). An author's name can't be required of scans: Akaike's page 1 reads `AI(AIKE`.
- **Review of the report at `--min 15`** (2026-12-21, 91 papers): (1) **a DOI cut back to its journal's** passes
  the registry check, because doi.org knows the journal: `10.1002/14651858` (*Cochrane Database of Systematic
  Reviews*, 25 citers) pooled 25 different reviews (`…14651858.CD0xxxxx`), and `10.1158/1078-0432` 13. Crossref
  types them `journal`; such DOIs (and `book-series`, `proceedings-series`, `report-series`) are left off.
  (2) **Crossref text carries markup**: 26 cached titles had JATS tags (`Ti<sub>3</sub>AlC<sub>2</sub>`,
  `<scp>PEM</scp>`), 39 titles and 212 venues HTML entities, one venue escaped twice (`&amp;lt;BR&amp;gt;`,
  shown as text in the note). Cleaned on reading, so the cache needn't be fetched again; `doi_match.norm`
  already stripped both. (3) **Held but listed**, 5: a chapter whose container is a *series* (U-Net's is
  *Lecture Notes in Computer Science*; the library has the MICCAI volume under the chapter's title: now a
  chapter of ≥ 4 words matches a document of its whole title); a footnote mark glued to Crossref's title
  (*… A Unified View1*: ignored after a lowercase letter, so `CO2` keeps its digit); and three the owner set
  by hand: a JSTOR copy (stable URL `30036540` = DOI `10.2307/30036540`), an old Elsevier PDF whose title
  is still its cut download name (`Constrained-model-predictive-control--Stability-and-optimalit_2000_Automatic`)
  and a book whose download name has typos (*what a waste 2_0 … to 20250*). (4) Two library documents are
  titled *Summary for Policymakers*: one is the IPCC 2023 synthesis SPM, the other a chemistry Supporting
  Information file under the wrong title.
- **Held but still listed, again** (2026-12-22, 56 papers): (1) **a control character after a DOI**: BMJ's PRISMA
  2020 PDF has a backspace (U+0008) after `doi:10.1136/bmj.n71` on page 1, stored with the DOI, so the paper
  stayed #1 (47 citers) though held. `\s` matches neither control characters nor direction marks (U+200E):
  3,604 cited DOIs ended in one (U+0008 mostly, from CRC Press books; 14 of them beside a clean twin, their
  citers split). They only ever end a DOI, so DOIs now stop there (`CITATIONS_VERSION` 5; `crossref` re-reads
  page 1 of a library DOI holding one). (2) **Crossref keeps the subtitle apart**: *Additive Manufacturing
  Technologies* (3 words, too short for the book prefix rule) + *3D Printing, Rapid Prototyping, and Direct
  Digital Manufacturing*, the library's download name; `subtitle` wasn't asked for. Now it is (v22), records
  cached before are asked again once, and a title matches with and without it. (3) Not bugs: 18 listed papers were downloaded
  but not yet taken in (`add articles`); the IPCC 2023 Synthesis Report is held (a 186-page book) but Crossref
  types it `report` and titles it as a citation (*IPCC, 2023: Climate Change 2023: Synthesis Report.
  Contribution of ...*): only `meta --doi` can link it.
- **A ghost DOI** (2026-12-23): the list's #1, the IPCC 2013 WG1 *Summary for Policymakers*
  (`10.1017/cbo9781107415324.004`, 34 citers), was cited by none of them: their references name other works
  (most say "J. Chem. Inf. Model. 53(9), 1689–1699", a reference-manager catalogue error that pastes this DOI
  onto unrelated entries). Comparing each listed work's Crossref title with its citing references' text flagged
  ten works, but nine were genuine (titles glued in extraction, *TiO2Photocatalysis*; cut author lists; a
  *Scientific Status Summary:* prefix; the AR6 SPM): too noisy to act on, so known ghosts are listed by hand
  (`crossref.GHOST_DOIS`) and left off the list and the dossier, counted under *Left off*. The same check found
  five held papers listed for a missing or wrong page-1 DOI (Jambeck's *Plastic waste* carried the previous
  *Science* article's DOI, printed above its title), fixed with `meta --doi`. And the 2026-12-21 U-Net match
  offered `meta --doi` with the chapter's DOI for the 801-page volume: setting it would have marked the volume
  as the paper. A document of a chapter's title over 100 pages (`CHAPTER_PAGES`) now holds it as its book.
  **A DOI on page 2**: reports and flagship books print it behind the cover ("Required citation: … https://
  doi.org/…"). The library's *The State of World Fisheries and Aquaculture* **2020** was the 2022 edition
  under a 2020 download name (cover and page 2 say 2022), and the NIST *AI RMF 1.0* held as an article; both
  were listed. Only 8 of 10,225 DOI-less documents show a DOI on page 2, so page 2 isn't read (an article's
  page 2 can cite other DOIs): `meta --doi` and `--title` fixed both.
- **Crossref titles use a dash before a subtitle too** (2026-12-30): *Climate Change 2021 – The Physical Science
  Basis* (#1 on the list) was held as *Climate Change 2021*, and book titles were cut at a colon only. Its two
  listed chapters were held as well. Its DOI is on page 2 (see above): `meta --doi`.
- **A wrongly named download blocks the right one** (2026-12-30): the 2022 FAO report came as `… Aquaculture
  2020.pdf`. That name is recorded, and the DOI is on page 2, so dedupe's filename tier would delete a real 2020
  edition of the same name. Save it under another name.
- **A second download of a compressed file isn't recognised by its hash** (2026-12-25): the `doc_id` is the hash of
  the compressed bytes, so the original's is lost. 18 documents were in the library twice, four of them from that
  day's run (*Independent Thoughts and Exploration in Physics*, both books); the pairs' stored texts are identical,
  yet the text tiers passed the originals over (why isn't known: the originals are gone). `compress` now keeps the
  original's hash (`original_files`, schema v23). For older files, `compression_log` has the original's size and
  page count, but those alone aren't enough: 2 of the 20 pairs agreeing on both were different papers (0.9 and
  2.0 MB), so the title or the text must agree too. That matches 18 of 18 and neither false pair.
- **Papers without a Crossref record had no title to match** (2026-12-25): ResNet and GAN, cited by their arXiv DOIs
  and held under others, stayed on the list. They are now matched by the title that two or more references give whole.
- **A PDF from *Science* can open on the end of the previous article**, its own title below the 40 lines
  `doi_match` read then (*Electric Field Effect ...*, #3 on the list though held): set with `meta --doi`.
- **A title is often low on page 1's text** (2026-12-30): some PDFs hold the body columns before the title (*Nature*,
  *Nature Reviews*, *Climate Research*), scans split it over 5–8 lines, and a footnote mark sticks to the surname
  (`Nitta1`). 12 held papers had no DOI for such reasons; reading all of page 1 finds 8 of them, with no wrong match
  among the 255 DOI-less articles. Not found: garbled scans (*Bagging predictors*, `BBEIMAN`; *Projector
  augmented-wave method*), Otsu (page 1 opens on another article) and books: set with `meta --doi`. Below
  line 40 the author must follow the title: the *Nearest Neighbor* scan opens on the previous article's references,
  one of them a listed paper (Miller, *The magical number seven*), author first. Titles under 4 words keep the old limits, as *Q-learning* and *Smart manufacturing* fill lines of other papers.
- **A valid DOI on page 1 may be another paper's** (2026-12-30): the previous article's, on the shared page
  (two *Science* papers, one *NEJM*), one cited in the abstract (*Three pillars of sustainability*), or the
  volume's, its chapter suffix split off (`10.1007/978-3-319-46448-0 2`, SSD). Set with `meta --doi`; ingest still
  takes the first DOI. The report's *Held under another DOI* section is where they show.
- **A notice prints the original paper's DOI, often first** (2026-12-24): Elsevier's corrigenda, errata, withdrawal
  notices and comments carry `DOI of original article: https://doi.org/…`, and page-1 extraction took it. 56 of the
  60 articles with that marker held a wrong DOI, 17 of them full *European Journal of Control* papers whose
  "original article" is a *Publisher's Note*. Valid DOIs, so no format check saw it; comparing library titles with
  Crossref's for the same DOI did. The cost: on 2026-12-19 dedupe deleted *Synthesis and investigation of catalytic
  HER/OER performances of Al2SSe…* as a copy of its corrigendum. Now the marked DOI is excluded and the document's
  own is another of the same registrant (2011–2021 notices print theirs before the marker, later ones after it;
  a notice can also quote a reference's DOI), `crossref` re-reads such pages, and dedupe never matches a paper with a
  notice (`identity.is_notice`) by name, DOI or fuzzy text. Papers that quote another DOI on page 1 without the
  marker are still misread (2 found, plus a comment quoting its references: `meta --doi`).
- **exFAT keeps modification times in 2-second steps** (2026-12-24): books moved to `D:\` looked changed and were
  extracted and indexed again on the next `add books` (39 that day). `ingest` allows 2 s of difference at equal size.
- **DOI case varies**: page-1 DOIs are stored as printed (Kluwer `10.1023/A:…`; 16 mixed-case in the library),
  learned ones lowercase. Compare `lower(doi)` everywhere (dedupe's DOI tier and `sweep` didn't before v18).
- **A document's kind doesn't say where its PDF is** (2026-12-24): 49 book notes linked to a PDF missing from `D:\`. 44 are the V2 text-only books (`text_source 'v2'`, no PDF anywhere); 5 are PDFs in `articles/` that became books by page count (≥ 100 pages, no DOI). `export` now picks the PDF folder from `source_path`, and shows "text only, no PDF" instead of a dead link. To check notes against files, go by `documents.source_path` and `text_source`, not by `kind`.
- **Papers dropped into `books/` were filed as books** (2026-12-24): that folder was always kind 'book'. 2 of 10,121:
  *energies-12-03692* (15 pp.) and a *Scientific Reports* paper (23 pp.). `ingest books` now makes a document an article
  when it has < 100 pages and a DOI that isn't a book's (`/978…`). Pages alone would be wrong: 70+ real books have
  < 100 pages (*Midwifery Skills*, 54; an ICOLD position paper, 18).

## Vocabulary and definitions

- **Acronyms in clustering:** an acronym joins only its *dominant* expansion in the text (`soc` → state of charge 349, not solid oxide cell 11), and two expansions of one acronym merge only with the same initials **and** head word (proton exchange / polymer electrolyte membrane fuel cell). An expansion needs evidence in the text: "PEM fuel cell" joins PEMFC only because articles define `PEM`.
- **Books supply most definitions:** 1,280 of the first run's 1,625 mined primary definitions came from books (textbooks define; papers mostly don't). On articles alone, coverage was 40%.
- **Definition sentences need shape filters, not just patterns:** "X are W…" is mostly passives ("are fitted using…") unless W is a noun with a class clause ("…devices that…"); "The X is…" is usually the paper's own object. Evaluative openers ("a promising approach", "the most used") are scored down. A weak best sentence (score <0.2) yields to a relevant Wikipedia lead as the primary definition, without dropping it.
- **Wikipedia titles:** normalized labels lose hyphens and capitals ("condition based maintenance" finds no page); the authors' commonest spelling is tried first. A redirect can change the subject ("sliding mode observer" → *Sliding mode control*): accepted only if every stem of the label is in the extract.

## Tagging and evaluation

- **Generic one-word concepts dominate naive tagging:** *control* was wrong in the top 5 of 407 hidden articles and right in 5. One-word, non-acronym labels give no label hits (they're tagged by profile only), and documents rank tags by score × a concept-IDF weight (`concept_stats`): P@5 0.200 → 0.248, R@10 0.591 → 0.655.
- **V2's fuel-cell book labels are keyword counts, not judgements:** its weak-signal "fuel-cell" books include petroleum, heavy-metal and power-engineering handbooks. `eval --books` reports recall per V2 `fc_signal` tier (≥2000: 84% in the top 10; <1000: 29%); only the strong tier is a real test.
- **Books and articles score on different scales:** median inferred-tag score 0.60 for books vs 1.40 for articles (books' coverage fractions are smaller), so thresholds on raw scores need one value per kind (`REVIEW_BANDS`: each kind's p75–p90). Agreement with author keywords rises steadily with the score, with no knee to cut at.
- **The article hold-out must drop page 1:** it prints the keywords being predicted. Chunks starting on page 1 are excluded, which also matches how books are tagged.
- **`no-book` in the coverage report can be a tagging miss** (2026-12-13): *controllability* and *observability*
  are tagged on no book, yet `search controllability --kind book` finds 3,000+ chunks and the concept's definitions
  were mined from control textbooks (*Modern Digital Control Systems* p. 206). The concept was learned from 5
  unrelated articles (fractional-order systems, blood glucose), and its profile doesn't match textbook chunks. A
  thin concept whose definition comes from a book is worth checking before buying for it. Also, broad concepts
  hold most documents by inheritance (`n_chunks` 0): *observer* has 373 of its 388 that way, so coverage counts a
  document substantive for a broad concept when it is for a narrower one.
- **An acronym can tag a whole unrelated book** (2026-12-13): the reading queue picked *Introduction to PCM
  Telemetering Systems* (pulse-code modulation) as the book for *phase change material*, whose acronym is PCM. A
  book that uses the acronym on every page looks perfectly focused, so the queue's focus rule favours it. Fixed
  per book with `review reject`; a fix in the tagger would need the acronym's expansion nearby.

## Ranking

- **V3's ranking had no effective IDF.** Its idf term was multiplied by a stem's share of the corpus (~1e-5), so it ranked by raw-count cosine. V4 uses sublinear TF-IDF cosine instead.
- **Long prompts break plain TF-IDF ranking:** over a 100–1,400-term prompt, a few rare words carry the score (the resume prompt's top book matched on *gitignore, github*; the wind-turbine prompt's on *superalloy*). Damping the prompt's term weights, scoring section coverage and the document's title fixed those. The title signal mattered most in the grid: V2's top books for a topic are mostly ones whose title names it. The curated lists are a biased test set (picked from V2/V3's top ~100), so ticks in the vault are the real one.

## Synthesis and idea discovery

Measured 2026-12-29 on 16,692 articles and 10,404 books, for `synth` and `ideas`.

- **Fusing several searches doubles what one finds.** Recall of the articles the owner chose for three hand-made notes (15, 9 and 55 articles; the mean of the three) at 20 / 50 / 80 / 150: `query` 0.08 / 0.10 / 0.18 / 0.29, `synth` 0.25 / 0.36 / 0.41 / 0.42. One channel alone at 80: abstracts 0.27, full text 0.26, TF-IDF 0.18, concept tags 0.04. Weights were tuned on the same three notes, so this flatters `synth`; rerun `synth --eval` as notes are added.
- **Tried and dropped for retrieval:** sub-queries for narrower concepts (recall at 20 fell from 0.25 to 0.19); a neural reranker (ms-marco-MiniLM-L6-v2, 0.28 at 80 against 0.39 without it in the same run; fused, 0.40, no gain worth 6 s); demoting documents that don't name the subject (0.41 → 0.34 at 80).
- **"Predictive" and "prediction" share a stem**, so *model predictive control* drifts to battery-life *prediction models*. The subject is matched as a phrase, and sentences are scored on the question's own words, not on the feedback vector.
- **A general NLI model doesn't find contradictions between papers:** 0 of its 18 surest were real, as different systems and conditions read as contradiction. A negation rule and a differing-figures rule were 0 of 8 each. So a conflict needs opposite direction words in two findings as well, and most notes have none. Trade-offs that authors state themselves (*at the expense of*, *whereas*) turned out more useful. Entailment both ways is real about half the time, by hand.
- **Popularity predicts new concept pairs almost as well as the graph does.** Articles before 2026, scored on the 4,997 pairs first made in 2026 (chance 0.15%): popularity P@100 0.31, P@1000 0.159; shared neighbours (Adamic–Adar) 0.29 and 0.175. Among pairs of equal popularity the graph does add something: AUC 0.625 against 0.528. NPMI, the usual default, is far worse (P@100 0.05), as it favours rare pairs. Citation links and a "surprise" term added nothing. So `ideas` calls its output leads.
- **Checking quotes against the PDFs needs NFKC:** pages hold ligatures (*ﬁ*) that ingest stores as letters. With that, 113 of 113 article quotes in three notes were on the PDF page given.
- **numpy in the conda env needs `Library\bin` on PATH.** Calling the env's `python.exe` without activating it dies in MKL with exit code 127 and no message.

## Performance and robustness

- **A worker timeout on Windows counted process start-up** (2026-12-13): `future.result(timeout)` runs from submission, and a new worker is a fresh Python that imports the extractor. Under load that took longer than the tests' 4 s timeout, so the crash test failed about one run in three (a healthy file and a crash were reported as timed out). Each pool now runs a no-op task that loads the work function's module before any timed wait. In production (`PDF_TIMEOUT` 600 s) it never showed.
- **Tokenizer speed:** on punctuation-free text, NLTK `word_tokenize` equals `str.split()` plus 6 Treebank splits (`cannot` → `can not`, …). V4's `tokenize` uses that and is ~45× faster, with identical output. It is checked against the frozen V3 output (`tests/golden/`) and against `tokenize_reference` on real text.
- **A correlated `NOT EXISTS … lower(doi)` was planned as a full index scan per row**: minutes at 918k citations. `missing` uses `NOT IN (SELECT lower(doi) …)` (5.7 s). Check `EXPLAIN QUERY PLAN` for `SCAN` inside correlated subqueries on big tables.
- **Regex catastrophic backtracking on book pages:** a citation pattern with nested repetition (`(?:Author year;)+`) took >1 s per page on long author-year lists and hung the full scan. Patterns run over book text need no nested quantifiers; a test keeps dense citation pages under 0.5 s.
- **Dedupe's fuzzy tier compares a long download with thousands of books:** its ±2% length band is on canonical text cut at 20,000 words, which every book reaches. Library sketches built on first use made the first `add` after the library build run for tens of minutes; `update_fingerprints` now builds the sketch with the text hash (a one-time backfill of rows without one, with progress, at the start of dedupe).
- **A content digest must not depend on row order:** the tag fingerprint hashed the profile matrix row by row. When the topics moved from files (`sorted(glob)`, case-insensitive on Windows) to `wiki_topics` (`ORDER BY title`), identical profiles got a new digest and would have retagged the library (~21 min) for nothing. `profiles.digest` now sorts rows by concept id.
- **Live recommendations didn't scale:** scoring one seed against the library cost ~0.4 s (the text product alone 0.2 s, the concept SQL 0.17 s), so `export --related 10` took ~3 h per run and nothing was reused. In blocks of 500 seeds the same products cost ~10 ms per document. Hence `related` stores candidates and `recommend` reads them. With the 0.25 floor, a citation alone (0.15) no longer makes a candidate; a pair also needs shared text or concepts.
