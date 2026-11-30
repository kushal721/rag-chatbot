"""Heading-aware chunking (app/ingest/chunk.py)."""

import itertools

import pytest

from app.ingest.chunk import PATH_SEPARATOR, Chunk, chunk_document, estimate_tokens
from app.ingest.parse import Page, ParsedDocument, parse_document

SEP = PATH_SEPARATOR


def md(text: str) -> ParsedDocument:
    return ParsedDocument("markdown", (Page(None, text),))


def chunks(text: str, target: int = 350, overlap: int | None = None) -> list[Chunk]:
    """Default overlap scales with small test targets (50 at the real 350 target)."""
    overlap = min(50, target // 7) if overlap is None else overlap
    return chunk_document(md(text), target_tokens=target, overlap_tokens=overlap)


def sentences(n: int, word: str = "word") -> str:
    """n sentences of 5 tokens each: 'S1 word word word.'"""
    return " ".join(f"S{i} {word} {word} {word}." for i in range(1, n + 1))


# --- Sections and heading paths ------------------------------------------------------------


def test_never_mixes_sections() -> None:
    result = chunks("## Alpha\nAlpha text here.\n\n## Beta\nBeta text here.")
    assert len(result) == 2
    assert "Alpha" in result[0].text and "Beta" not in result[0].text
    assert "Beta" in result[1].text and "Alpha" not in result[1].text


def test_nested_heading_paths() -> None:
    text = """# Annapurna Base Camp
Intro.
## Itinerary
Day 1.
### Day 6
Deurali to ABC.
## Packing
Boots.
# Other
Something else."""
    paths = [c.heading_path for c in chunks(text)]
    assert paths == [
        "Annapurna Base Camp",
        f"Annapurna Base Camp{SEP}Itinerary",
        f"Annapurna Base Camp{SEP}Itinerary{SEP}Day 6",
        f"Annapurna Base Camp{SEP}Packing",
        "Other",
    ]


def test_heading_stays_with_first_paragraph() -> None:
    [chunk] = chunks("## Itinerary\nDay 1: Kathmandu to Pokhara.")
    assert chunk.text == "## Itinerary\n\nDay 1: Kathmandu to Pokhara."


def test_heading_glued_even_when_section_is_long() -> None:
    result = chunks(f"## Long\n{sentences(12)}", target=20, overlap=0)
    assert result[0].text.startswith("## Long\n\nS1 word")
    assert all(not c.text.endswith("## Long") for c in result)


def test_heading_only_sections_produce_no_chunk() -> None:
    result = chunks("# Title\n## Section\nBody text.")
    assert len(result) == 1
    assert result[0].heading_path == f"Title{SEP}Section"
    assert result[0].text == "## Section\n\nBody text."


def test_text_before_first_heading_has_empty_path() -> None:
    result = chunks("Preamble text.\n\n## Later\nMore.")
    assert result[0].heading_path == "" and result[0].text == "Preamble text."


def test_heading_with_closing_hashes() -> None:
    assert chunks("## Permits ##\nACAP and TIMS.")[0].heading_path == "Permits"


def test_only_headings_gives_no_chunks() -> None:
    assert chunks("# A\n## B\n### C") == []


def test_embedding_text_prepends_path() -> None:
    [chunk] = chunks("# ABC\n## Itinerary\nDay 6.")
    assert chunk.embedding_text == f"ABC{SEP}Itinerary\n\n## Itinerary\n\nDay 6."
    [plain] = chunks("No headings here.")
    assert plain.embedding_text == "No headings here."


# --- Packing and overlap -------------------------------------------------------------------


def test_short_section_is_one_chunk() -> None:
    assert len(chunks(f"## S\n{sentences(5)}")) == 1


def test_long_section_respects_target() -> None:
    result = chunks(sentences(40), target=30, overlap=8)
    assert len(result) > 1
    assert all(estimate_tokens(c.text) <= 30 for c in result)


def test_overlap_repeats_trailing_sentences() -> None:
    result = chunks(sentences(12), target=20, overlap=6)
    for previous, current in itertools.pairwise(result):
        last_sentence = previous.text.split(". ")[-1].rstrip(".")
        assert current.text.startswith(last_sentence)


def test_no_overlap_when_zero() -> None:
    result = chunks(sentences(12), target=20, overlap=0)
    seen: list[str] = []
    for chunk in result:
        for sentence in chunk.text.split(". "):
            assert sentence.rstrip(".") not in seen
            seen.append(sentence.rstrip("."))


def test_all_text_is_kept() -> None:
    text = sentences(30)
    joined = " ".join(c.text for c in chunks(text, target=25, overlap=0))
    assert joined == text


def test_long_sentence_split_by_words() -> None:
    long_sentence = " ".join(f"w{i}" for i in range(100)) + "."
    result = chunks(long_sentence, target=20, overlap=0)
    assert len(result) >= 5
    assert all(estimate_tokens(c.text) <= 20 for c in result)
    assert " ".join(c.text for c in result) == long_sentence


def test_separate_paragraphs_join_with_blank_line() -> None:
    [chunk] = chunks("First paragraph.\n\nSecond paragraph.")
    assert chunk.text == "First paragraph.\n\nSecond paragraph."


def test_multiline_paragraph_joined_with_spaces() -> None:
    [chunk] = chunks("Line one\nline two\nline three.")
    assert chunk.text == "Line one line two line three."


# --- Never split tables, lists, code -------------------------------------------------------


TABLE = "| Day | Route | Altitude |\n|---|---|---|\n" + "\n".join(
    f"| {d} | Village {d} to Village {d + 1} | {2000 + d * 100} m |" for d in range(1, 21)
)


def test_table_never_split() -> None:
    result = chunks(f"## Itinerary\nOverview text.\n\n{TABLE}\n\nAfter the table.", target=40)
    holders = [c for c in result if "| Day | Route |" in c.text]
    assert len(holders) == 1
    assert TABLE in holders[0].text
    assert sum(c.text.count("| 20 |") for c in result) == 1


def test_table_not_carried_as_overlap() -> None:
    result = chunks(f"{TABLE}\n\n{sentences(10)}", target=30, overlap=10)
    assert sum("| Day |" in c.text for c in result) == 1


LIST = "\n".join(f"- Item {i}: down jacket, gloves and a warm hat" for i in range(1, 16))


def test_list_never_split() -> None:
    result = chunks(f"## Packing\nWhat to bring.\n\n{LIST}\n\nRent the rest in Thamel.", target=30)
    holders = [c for c in result if "- Item 1:" in c.text]
    assert len(holders) == 1
    assert LIST in holders[0].text


def test_loose_and_nested_list_is_one_block() -> None:
    loose = (
        "1. First step\n   with a continuation line\n\n2. Second step\n   - nested detail\n3. Third"
    )
    result = chunks(f"{loose}\n\nAfterwards.", target=12, overlap=0)
    holders = [c for c in result if "1. First step" in c.text]
    assert len(holders) == 1 and loose in holders[0].text
    assert result[-1].text == "Afterwards."


def test_paragraph_followed_directly_by_list() -> None:
    [chunk] = chunks("Bring these:\n- boots\n- poles")
    assert chunk.text == "Bring these:\n\n- boots\n- poles"


def test_code_block_kept_whole_and_not_parsed() -> None:
    code = "```\n# not a heading\n\n| not | a table |\n- not a list\n```"
    result = chunks(f"## Example\n{code}\n\nText.")
    assert len(result) == 1
    assert code in result[0].text
    assert result[0].heading_path == "Example"


def test_unclosed_code_fence_runs_to_end() -> None:
    [chunk] = chunks("```\ncode line\n# still code")
    assert chunk.text == "```\ncode line\n# still code"


def test_oversized_block_is_its_own_chunk() -> None:
    result = chunks(f"Before.\n\n{LIST}\n\nAfter.", target=10, overlap=0)
    assert [c.text for c in result] == ["Before.", LIST, "After."]


# --- PDF pages and plain text --------------------------------------------------------------


def test_pdf_page_numbers() -> None:
    doc = ParsedDocument("pdf", (Page(1, sentences(4)), Page(2, sentences(4, "other"))))
    small = chunk_document(doc, target_tokens=20, overlap_tokens=0)
    assert [(c.page_from, c.page_to) for c in small] == [(1, 1), (2, 2)]
    [whole] = chunk_document(doc, target_tokens=350, overlap_tokens=0)
    assert (whole.page_from, whole.page_to) == (1, 2)


def test_markdown_has_no_page_numbers() -> None:
    [chunk] = chunks("Some text.")
    assert (chunk.page_from, chunk.page_to) == (None, None)


def test_plain_text_hash_lines_are_not_headings() -> None:
    doc = ParsedDocument("text", (Page(None, "# Not a heading\nJust text."),))
    [chunk] = chunk_document(doc)
    assert chunk.heading_path == ""
    assert chunk.text == "# Not a heading Just text."


# --- General -------------------------------------------------------------------------------


def test_indexes_are_sequential_and_deterministic() -> None:
    text = f"# A\n{sentences(20)}\n## B\n{sentences(20)}"
    first = chunks(text, target=30)
    assert [c.index for c in first] == list(range(len(first)))
    assert first == chunks(text, target=30)


def test_no_empty_chunks() -> None:
    result = chunks(f"# A\n\n\n## B\n{sentences(30)}\n\n\n## C\n\n{TABLE}", target=25)
    assert all(c.text.strip() for c in result)


@pytest.mark.parametrize(("target", "overlap"), [(0, 0), (10, 10), (10, -1)])
def test_invalid_parameters(target: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        chunks("text", target=target, overlap=overlap)


def test_with_parser_end_to_end() -> None:
    raw = (
        "---\nslug: abc-trek\ntitle: Annapurna Base Camp Trek\neffective_date: 2026-12-01\n---\n"
        f"# Annapurna Base Camp Trek\n\n## Itinerary\n\n{TABLE}\n\n## Best seasons\n\n"
        "Spring and autumn have the clearest views."
    )
    doc = parse_document("abc-trek.md", raw.encode(), max_bytes=1_000_000)
    result = chunk_document(doc)
    assert [c.heading_path for c in result] == [
        f"Annapurna Base Camp Trek{SEP}Itinerary",
        f"Annapurna Base Camp Trek{SEP}Best seasons",
    ]
    assert TABLE in result[0].text
