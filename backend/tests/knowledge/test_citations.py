import pytest

from app.knowledge import (
    Citation,
    CitationRegistry,
    cited_labels,
    label_number,
    next_label_number,
    rewrite_labels,
    strip_markers,
)


def citation(label: str, chunk: str) -> Citation:
    return Citation(
        label=label, document_id="d", filename="f.pdf", page=1, chunk_id=chunk, excerpt=chunk
    )


def test_cited_labels_reads_single_and_grouped_markers_in_order():
    text = "A [S2]. B [S1, S3]; C [ S2 ] and [S4;S1]. Not a marker: S5, [x], array[1]."
    assert cited_labels(text) == ["S2", "S1", "S3", "S4"]


def test_rewrite_is_simultaneous_so_swaps_work():
    text = "x [S1] y [S2] z [S1, S2, S9]"
    assert rewrite_labels(text, {"S1": "S2", "S2": "S1"}) == "x [S2] y [S1] z [S2, S1, S9]"


def test_strip_markers():
    assert strip_markers("Due 12 March [S1, S2]. Fee [S3].") == "Due 12 March . Fee ."


def test_label_helpers():
    assert label_number("S12") == 12
    with pytest.raises(ValueError):
        label_number("12")
    assert next_label_number([]) == 1
    assert next_label_number([citation("S2", "a"), citation("S7", "b")]) == 8


def test_registry_gives_one_run_wide_label_per_chunk():
    registry = CitationRegistry()
    # Two agents ran at the same time and both numbered their passages from S1.
    first, first_cited = registry.adopt(
        "Deadline [S1]. Fee [S2].", [citation("S1", "deadline"), citation("S2", "fee")]
    )
    second, second_cited = registry.adopt(
        "Guarantee [S1]. Deadline again [S2]. Unused passage not cited.",
        [citation("S1", "guarantee"), citation("S2", "deadline"), citation("S3", "unused")],
    )

    assert first == "Deadline [S1]. Fee [S2]."
    assert second == "Guarantee [S3]. Deadline again [S1]. Unused passage not cited."
    assert [(c.label, c.chunk_id) for c in second_cited] == [
        ("S1", "deadline"),
        ("S3", "guarantee"),
    ]
    assert [c.label for c in first_cited] == ["S1", "S2"]


def test_adopt_keeps_inherited_citations_that_the_output_reuses():
    registry = CitationRegistry()
    _, inherited = registry.adopt(
        "Deadline [S1]. Fee [S2].", [citation("S1", "a"), citation("S2", "b")]
    )

    # A writer agent without retrieval rewrites the result, keeping one label.
    output, cited = registry.adopt("Report: the deadline is near [S1].", [], inherited)
    assert output == "Report: the deadline is near [S1]."
    assert [(c.label, c.chunk_id) for c in cited] == [("S1", "a")]

    # An agent with retrieval adds new passages after the inherited labels.
    output, cited = registry.adopt(
        "Deadline [S1], penalty [S3].", [citation("S3", "penalty")], inherited
    )
    assert [(c.label, c.chunk_id) for c in cited] == [("S1", "a"), ("S3", "penalty")]


def test_unknown_labels_are_not_cited():
    output, cited = CitationRegistry().adopt("Claim [S7].", [citation("S1", "a")])
    assert output == "Claim [S7]." and cited == []


def test_registry_keeps_the_labels_of_known_citations():
    # A resumed run reuses results cited as S1 and S4: their passages keep those
    # labels, and new passages are labelled after the highest one.
    registry = CitationRegistry([citation("S1", "a"), citation("S4", "d")])

    output, cited = registry.adopt(
        "Old [S1]. New [S2].", [citation("S1", "a"), citation("S2", "new")]
    )

    assert output == "Old [S1]. New [S5]."
    assert [(c.label, c.chunk_id) for c in cited] == [("S1", "a"), ("S5", "new")]
