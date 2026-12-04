from studyapp.corpus.chunk import chunk_text


def _words(n):
    return "\n".join(f"w{i}" for i in range(n))


def test_empty_text_has_no_chunks():
    assert chunk_text("   \n ") == []


def test_chunks_cover_text_without_overlap():
    text = _words(2500)
    chunks = chunk_text(text, words_per_chunk=1000, min_tail_words=200)
    assert [c.n_tokens for c in chunks] == [1000, 1000, 500]
    assert [c.seq for c in chunks] == [0, 1, 2]
    for a, b in zip(chunks, chunks[1:]):
        assert a.char_end <= b.char_start                       # no overlap
        assert text[a.char_end:b.char_start].strip() == ""     # nothing skipped
    assert text[chunks[0].char_start:chunks[0].char_end].split()[0] == "w0"
    assert text[chunks[-1].char_start:chunks[-1].char_end].split()[-1] == "w2499"


def test_short_tail_merges_into_previous_chunk():
    chunks = chunk_text(_words(2100), words_per_chunk=1000, min_tail_words=200)
    assert [c.n_tokens for c in chunks] == [1000, 1100]


def test_short_document_is_one_chunk():
    chunks = chunk_text(_words(50), words_per_chunk=1000, min_tail_words=200)
    assert len(chunks) == 1 and chunks[0].n_tokens == 50
