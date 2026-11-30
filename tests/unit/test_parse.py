"""Document parsing (app/ingest/parse.py): PDF, Markdown with front matter, text."""

import io
from datetime import date

import pytest
from pypdf import PdfWriter

from app.ingest.parse import ParseError, document_kind, parse_document
from tests.pdfs import make_pdf

MB = 1_048_576

MD = """---
slug: abc-trek
title: Annapurna Base Camp Trek
effective_date: 2026-12-01
valid_until:
---
# Annapurna Base Camp Trek

## Itinerary
Day 6: Deurali to ABC (4,130 m).
"""


def parse(filename: str, data: bytes | str, max_bytes: int = 10 * MB):  # type: ignore[no-untyped-def]
    raw = data.encode() if isinstance(data, str) else data
    return parse_document(filename, raw, max_bytes=max_bytes)


# --- Markdown ------------------------------------------------------------------------------


def test_markdown_front_matter() -> None:
    doc = parse("abc-trek.md", MD)
    assert doc.kind == "markdown"
    assert doc.front_matter is not None
    assert doc.front_matter.slug == "abc-trek"
    assert doc.front_matter.title == "Annapurna Base Camp Trek"
    assert doc.front_matter.effective_date == date(2026, 12, 1)
    assert doc.front_matter.valid_until is None


def test_markdown_body_excludes_front_matter_and_keeps_headings() -> None:
    doc = parse("abc-trek.md", MD)
    assert doc.text.startswith("# Annapurna Base Camp Trek")
    assert "## Itinerary" in doc.text
    assert "slug:" not in doc.text
    assert [p.number for p in doc.pages] == [None]


def test_markdown_valid_until() -> None:
    doc = parse("old.md", MD.replace("valid_until:", "valid_until: 2025-12-31").replace(
        "2026-12-01", "2025-01-01"))  # fmt: skip
    assert doc.front_matter is not None
    assert doc.front_matter.valid_until == date(2025, 12, 31)


def test_markdown_without_front_matter() -> None:
    doc = parse("notes.markdown", "# Packing\n\n- Down jacket\n")
    assert doc.front_matter is None
    assert doc.text == "# Packing\n\n- Down jacket"


def test_horizontal_rule_later_is_not_front_matter() -> None:
    doc = parse("x.md", "# Title\n\n---\n\nMore text")
    assert doc.front_matter is None
    assert "---" in doc.text


@pytest.mark.parametrize(
    ("front_matter", "match"),
    [
        ("slug: ABC Trek\ntitle: t\neffective_date: 2026-12-01", "slug"),
        ("slug: abc\neffective_date: 2026-12-01", "title"),
        ("slug: abc\ntitle: t\neffective_date: next week", "effective_date"),
        ("slug: abc\ntitle: t", "effective_date"),
        ("slug: abc\ntitle: t\neffective_date: 2026-12-01\nvalid_until: 2026-01-01", "before"),
        ("slug: abc\ntitle: t\neffective_date: 2026-12-01\nauthor: me", "author"),
        ("slug: [unclosed\ntitle: t", "not valid YAML"),
        ("- just\n- a list", "key: value"),
    ],
)
def test_invalid_front_matter(front_matter: str, match: str) -> None:
    with pytest.raises(ParseError, match=match):
        parse("doc.md", f"---\n{front_matter}\n---\n# Body\n")


def test_unclosed_front_matter() -> None:
    with pytest.raises(ParseError, match="no closing"):
        parse("doc.md", "---\nslug: abc\n# Body without closing\n")


def test_front_matter_only_has_no_content() -> None:
    with pytest.raises(ParseError, match="no text content"):
        parse("doc.md", "---\nslug: abc\ntitle: t\neffective_date: 2026-12-01\n---\n\n")


# --- Text and encoding ---------------------------------------------------------------------


def test_plain_text() -> None:
    doc = parse("faq.txt", "Q: Is there wifi?\nA: In most teahouses.\n")
    assert doc.kind == "text"
    assert doc.text == "Q: Is there wifi?\nA: In most teahouses."
    assert doc.front_matter is None


def test_text_front_matter_not_parsed() -> None:
    assert parse("x.txt", "---\nslug: a\n---\nbody").front_matter is None


def test_windows_line_endings_and_bom() -> None:
    bom = b"\xef\xbb\xbf"
    doc = parse("x.md", bom + b"# Title\r\n\r\nLine one\rLine two\r\n")
    assert doc.text == "# Title\n\nLine one\nLine two"


def test_unicode_text_kept() -> None:
    assert "नमस्ते" in parse("x.txt", "नमस्ते — welcome to Nepal").text


def test_invalid_utf8() -> None:
    with pytest.raises(ParseError, match="UTF-8"):
        parse("x.txt", b"caf\xe9 latin-1")


def test_binary_content() -> None:
    with pytest.raises(ParseError, match="binary"):
        parse("x.txt", b"text\x00more")


def test_blank_text() -> None:
    with pytest.raises(ParseError, match="no text content"):
        parse("x.txt", "  \n\n ")


# --- Size and type -------------------------------------------------------------------------


def test_empty_file() -> None:
    with pytest.raises(ParseError, match="empty"):
        parse("x.txt", b"")


def test_too_large() -> None:
    with pytest.raises(ParseError, match="over the 1 MB limit"):
        parse("x.txt", b"a" * (MB + 1), max_bytes=MB)


def test_exactly_at_limit_ok() -> None:
    assert parse("x.txt", b"a" * 100, max_bytes=100).text == "a" * 100


@pytest.mark.parametrize("name", ["slides.pptx", "report.docx", "image.png", "script.py", "noext"])
def test_unsupported_types(name: str) -> None:
    with pytest.raises(ParseError, match="unsupported file type"):
        parse(name, "hello")


def test_extension_is_case_insensitive() -> None:
    assert document_kind("ABC-TREK.MD") == "markdown"
    assert document_kind("Guide.PDF") == "pdf"


def test_pdf_disguised_as_markdown() -> None:
    with pytest.raises(ParseError, match="doesn't match"):
        parse("notes.md", make_pdf(["hello"]))


def test_text_disguised_as_pdf() -> None:
    with pytest.raises(ParseError, match="doesn't match"):
        parse("guide.pdf", "just text")


# --- PDF -----------------------------------------------------------------------------------


def test_pdf_pages_numbered() -> None:
    doc = parse("guide.pdf", make_pdf(["Annapurna Base Camp overview", "Day 6: ABC (4,130 m)"]))
    assert doc.kind == "pdf"
    assert [p.number for p in doc.pages] == [1, 2]
    assert "Annapurna Base Camp overview" in doc.pages[0].text
    assert "4,130 m" in doc.pages[1].text
    assert doc.front_matter is None


def test_pdf_skips_empty_pages_but_keeps_numbers() -> None:
    doc = parse("guide.pdf", make_pdf(["First", "", "Third"]))
    assert [p.number for p in doc.pages] == [1, 3]


def test_pdf_without_text() -> None:
    with pytest.raises(ParseError, match="no extractable text"):
        parse("scan.pdf", make_pdf(["", ""]))


def test_corrupted_pdf() -> None:
    with pytest.raises(ParseError, match="could not read PDF"):
        parse("broken.pdf", b"%PDF-1.4\nthis is not really a pdf")


def test_encrypted_pdf() -> None:
    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.encrypt("secret", algorithm="RC4-128")
    buffer = io.BytesIO()
    writer.write(buffer)
    with pytest.raises(ParseError, match="password-protected"):
        parse("locked.pdf", buffer.getvalue())
