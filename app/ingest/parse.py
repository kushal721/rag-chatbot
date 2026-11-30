"""Uploaded file -> text with page numbers and optional Markdown front matter (FR-13).

Pure: bytes in, `ParsedDocument` out, no I/O. Uploads are untrusted (NFR-5): size and type
are checked, content must match the extension, and nothing in a file is ever executed.
"""

import io
import logging
import re
from dataclasses import dataclass
from datetime import date
from typing import Literal, Self

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from pypdf import PdfReader
from pypdf.errors import PdfReadError

DocumentKind = Literal["pdf", "markdown", "text"]

_EXTENSIONS: dict[str, DocumentKind] = {
    ".pdf": "pdf",
    ".md": "markdown",
    ".markdown": "markdown",
    ".txt": "text",
}
_PDF_MAGIC = b"%PDF-"
_FRONT_MATTER = re.compile(r"\A---[ \t]*\n(.*?)\n---[ \t]*(?:\n|\Z)", re.DOTALL)


class ParseError(Exception):
    """The file can't be used; the message says why (shown to the admin)."""


class FrontMatter(BaseModel):
    """Markdown front matter (data/sample-docs/README.md)."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)

    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9-]*$", max_length=80)
    title: str = Field(min_length=1)
    effective_date: date
    valid_until: date | None = None

    @model_validator(mode="after")
    def _dates_in_order(self) -> Self:
        if self.valid_until is not None and self.valid_until < self.effective_date:
            raise ValueError("valid_until is before effective_date")
        return self


@dataclass(frozen=True)
class Page:
    number: int | None  # 1-based for PDFs; None for Markdown and text
    text: str


@dataclass(frozen=True)
class ParsedDocument:
    kind: DocumentKind
    pages: tuple[Page, ...]
    front_matter: FrontMatter | None = None

    @property
    def text(self) -> str:
        return "\n\n".join(page.text for page in self.pages)


def document_kind(filename: str) -> DocumentKind:
    for extension, kind in _EXTENSIONS.items():
        if filename.lower().endswith(extension):
            return kind
    allowed = ", ".join(sorted(_EXTENSIONS))
    raise ParseError(f"{filename}: unsupported file type (allowed: {allowed})")


def parse_document(filename: str, data: bytes, *, max_bytes: int) -> ParsedDocument:
    """Check and parse an uploaded file. Raises ParseError with a reason the admin can act on."""
    kind = document_kind(filename)
    if not data:
        raise ParseError(f"{filename}: file is empty")
    if len(data) > max_bytes:
        raise ParseError(
            f"{filename}: {len(data) / 1_048_576:.1f} MB is over the "
            f"{max_bytes / 1_048_576:.0f} MB limit (MAX_UPLOAD_MB)"
        )
    is_pdf = data.startswith(_PDF_MAGIC)
    if (kind == "pdf") != is_pdf:
        raise ParseError(f"{filename}: content doesn't match the file extension")
    if kind == "pdf":
        return ParsedDocument("pdf", _pdf_pages(filename, data))
    text = _decode_text(filename, data)
    if kind == "text":
        return ParsedDocument("text", (Page(None, _require_text(filename, text)),))
    front_matter, body = _split_front_matter(filename, text)
    return ParsedDocument("markdown", (Page(None, _require_text(filename, body)),), front_matter)


def _decode_text(filename: str, data: bytes) -> str:
    try:
        text = data.decode("utf-8-sig")  # also strips a UTF-8 byte-order mark
    except UnicodeDecodeError as exc:
        raise ParseError(f"{filename}: not valid UTF-8 text (byte {exc.start})") from None
    if "\x00" in text:
        raise ParseError(f"{filename}: contains binary data")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _require_text(filename: str, text: str) -> str:
    text = text.strip()
    if not text:
        raise ParseError(f"{filename}: no text content")
    return text


def _split_front_matter(filename: str, text: str) -> tuple[FrontMatter | None, str]:
    if not text.startswith("---"):
        return None, text
    match = _FRONT_MATTER.match(text)
    if match is None:
        raise ParseError(f"{filename}: front matter starts with '---' but has no closing '---'")
    try:
        raw = yaml.safe_load(match.group(1)) or {}
    except yaml.YAMLError as exc:
        raise ParseError(f"{filename}: front matter is not valid YAML: {exc}") from None
    if not isinstance(raw, dict):
        raise ParseError(f"{filename}: front matter must be 'key: value' lines")
    try:
        front_matter = FrontMatter.model_validate(raw)
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(str(p) for p in e['loc']) or 'front matter'}: "
            f"{str(e['msg']).removeprefix('Value error, ')}"
            for e in exc.errors()
        )
        raise ParseError(f"{filename}: invalid front matter: {problems}") from None
    return front_matter, text[match.end() :]


def _pdf_pages(filename: str, data: bytes) -> tuple[Page, ...]:
    # pypdf logs warnings for minor PDF quirks; they aren't errors for us.
    logging.getLogger("pypdf").setLevel(logging.ERROR)
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise ParseError(f"{filename}: PDF is password-protected")
        pages = tuple(
            Page(number, (page.extract_text() or "").strip())
            for number, page in enumerate(reader.pages, start=1)
        )
    except ParseError:
        raise
    except (PdfReadError, ValueError, KeyError, TypeError, OSError) as exc:
        raise ParseError(f"{filename}: could not read PDF ({type(exc).__name__})") from None
    if not any(page.text for page in pages):
        raise ParseError(f"{filename}: PDF has no extractable text (scanned images need OCR)")
    return tuple(page for page in pages if page.text)
