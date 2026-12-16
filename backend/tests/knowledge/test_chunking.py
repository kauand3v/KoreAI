import random

import pytest

from app.knowledge import PageText, chunk_pages, split_text


def test_short_text_is_one_chunk():
    assert split_text("One short paragraph.", size=100, overlap=10) == ["One short paragraph."]
    assert split_text("   ", size=100, overlap=10) == []


def test_splits_prefer_paragraph_then_sentence_boundaries():
    text = "First paragraph here.\n\nSecond paragraph. It has two sentences."
    chunks = split_text(text, size=30, overlap=0)

    assert chunks == ["First paragraph here.", "Second paragraph.", "It has two sentences."]


def test_consecutive_chunks_overlap():
    words = [f"w{i}" for i in range(60)]
    chunks = split_text(" ".join(words), size=50, overlap=15)

    assert len(chunks) > 2
    for previous, current in zip(chunks, chunks[1:], strict=False):
        assert previous.split()[-1] in current.split()  # the boundary word is repeated


def test_a_word_longer_than_the_size_is_cut():
    assert split_text("x" * 25, size=10, overlap=0) == ["x" * 10, "x" * 10, "x" * 5]


@pytest.mark.parametrize("seed", range(20))
def test_chunks_respect_the_size_and_keep_every_word(seed):
    rng = random.Random(seed)  # noqa: S311 (test data, not security)
    vocabulary = ["alpha", "beta", "gamma.", "delta,", "epsilon", "\n", "\n\n", "zeta"]
    text = " ".join(rng.choice(vocabulary) for _ in range(rng.randint(50, 400)))
    size = rng.randint(30, 200)
    overlap = rng.randint(0, size // 3)

    chunks = split_text(text, size=size, overlap=overlap)

    assert all(0 < len(chunk) <= size for chunk in chunks)
    assert set(" ".join(chunks).split()) == set(text.split())


def test_invalid_sizes_are_rejected():
    with pytest.raises(ValueError):
        split_text("x", size=10, overlap=10)
    with pytest.raises(ValueError):
        split_text("x", size=0, overlap=0)


def test_chunks_keep_their_page_and_never_span_pages():
    pages = [
        PageText(number=1, text="Page one sentence. " * 8),
        PageText(number=2, text=""),
        PageText(number=3, text="Final page."),
    ]
    chunks = chunk_pages(pages, size=60, overlap=10)

    assert [c.index for c in chunks] == list(range(len(chunks)))
    assert {c.page for c in chunks} == {1, 3}
    assert chunks[-1].page == 3 and chunks[-1].text == "Final page."
    assert all("Final" not in c.text for c in chunks if c.page == 1)
