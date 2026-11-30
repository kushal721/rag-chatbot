"""Heading-aware chunking (docs/architecture.md section 2). Pure: no I/O.

1. Split into sections by Markdown headings; a chunk never spans two sections.
2. Inside a section, pack blocks up to about `target_tokens`, carrying about
   `overlap_tokens` of trailing sentences into the next chunk.
3. Tables, lists and code blocks are never split, and a heading always stays with its
   first block. Only paragraphs are split (by sentence, then by word if a single sentence is
   too long). A single unsplittable block bigger than the target becomes its own chunk.

Token counts are an estimate (words + punctuation), which is all packing needs.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Literal

from app.ingest.parse import ParsedDocument

PATH_SEPARATOR = " \u203a "  # single right angle quote, as in docs/architecture.md

_HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_FENCE = re.compile(r"^\s*(```|~~~)")
_TABLE_ROW = re.compile(r"^\s*\|")
_LIST_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+\S")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+")
_TOKEN = re.compile(r"\w+|[^\w\s]")

BlockKind = Literal["paragraph", "list", "table", "code"]


def estimate_tokens(text: str) -> int:
    return len(_TOKEN.findall(text))


@dataclass(frozen=True)
class Chunk:
    index: int
    text: str
    heading_path: str  # "" before the first heading or for documents without headings
    page_from: int | None
    page_to: int | None

    @property
    def embedding_text(self) -> str:
        """Text to embed: the heading path gives each chunk its context."""
        return f"{self.heading_path}\n\n{self.text}" if self.heading_path else self.text


@dataclass(frozen=True)
class _Heading:
    level: int
    title: str
    line: str
    page: int | None


@dataclass(frozen=True)
class _Block:
    kind: BlockKind
    text: str
    page: int | None


@dataclass(frozen=True)
class _Piece:
    """A unit for packing: a whole block, or one sentence group of a split paragraph."""

    text: str
    tokens: int
    page: int | None
    group: int  # pieces from the same paragraph share a group and join with a space
    splittable: bool  # True for paragraph text (can provide overlap)


# --- Block parsing ---------------------------------------------------------------------------


def _parse_blocks(text: str, page: int | None, markdown: bool) -> Iterator[_Heading | _Block]:
    lines = text.split("\n")
    i, n = 0, len(lines)
    while i < n:
        line = lines[i]
        if not line.strip():
            i += 1
            continue
        heading = _HEADING.match(line) if markdown else None
        if heading:
            yield _Heading(len(heading.group(1)), heading.group(2).strip(), line.strip(), page)
            i += 1
        elif fence := _FENCE.match(line):
            end = i + 1
            while end < n and not lines[end].lstrip().startswith(fence.group(1)):
                end += 1
            yield _Block("code", "\n".join(lines[i : end + 1]).rstrip(), page)
            i = end + 1
        elif _TABLE_ROW.match(line):
            end = i
            while end < n and _TABLE_ROW.match(lines[end]):
                end += 1
            yield _Block("table", "\n".join(lines[i:end]), page)
            i = end
        elif _LIST_ITEM.match(line):
            end = i
            while end < n:
                current = lines[end]
                if _LIST_ITEM.match(current) or (current[:1] in (" ", "\t") and current.strip()):
                    end += 1
                elif not current.strip() and _list_continues(lines, end):
                    end += 1  # blank line inside a loose list
                else:
                    break
            yield _Block("list", "\n".join(lines[i:end]).rstrip(), page)
            i = end
        else:
            end = i
            while end < n and lines[end].strip() and not _starts_block(lines[end], markdown):
                end += 1
            end = max(end, i + 1)
            yield _Block("paragraph", " ".join(s.strip() for s in lines[i:end]), page)
            i = end


def _starts_block(line: str, markdown: bool) -> bool:
    return bool(
        (markdown and _HEADING.match(line))
        or _FENCE.match(line)
        or _TABLE_ROW.match(line)
        or _LIST_ITEM.match(line)
    )


def _list_continues(lines: Sequence[str], blank: int) -> bool:
    for line in lines[blank + 1 :]:
        if line.strip():
            return bool(_LIST_ITEM.match(line) or line[:1] in (" ", "\t"))
    return False


# --- Splitting paragraphs into pieces --------------------------------------------------------


def _split_long(text: str, limit: int) -> list[str]:
    """Split text into parts of at most `limit` tokens: by sentence, then by word."""
    parts: list[str] = []
    for sentence in _SENTENCE_END.split(text):
        if estimate_tokens(sentence) <= limit:
            parts.append(sentence)
            continue
        words: list[str] = []
        for word in sentence.split():
            if words and estimate_tokens(" ".join([*words, word])) > limit:
                parts.append(" ".join(words))
                words = []
            words.append(word)
        if words:
            parts.append(" ".join(words))
    return parts


def _pieces(blocks: Sequence[_Block], target: int, first_group: int) -> list[_Piece]:
    pieces: list[_Piece] = []
    for offset, block in enumerate(blocks):
        group = first_group + offset
        if block.kind == "paragraph":
            for part in _split_long(block.text, target):
                pieces.append(_Piece(part, estimate_tokens(part), block.page, group, True))
        else:
            pieces.append(_Piece(block.text, estimate_tokens(block.text), block.page, group, False))
    return pieces


# --- Packing -------------------------------------------------------------------------------


def _join(pieces: Sequence[_Piece]) -> str:
    out = ""
    for previous, piece in zip([None, *pieces], pieces, strict=False):
        if previous is None:
            out = piece.text
        else:
            out += (" " if previous.group == piece.group else "\n\n") + piece.text
    return out


def _overlap_tail(pieces: Sequence[_Piece], overlap: int) -> list[_Piece]:
    """Trailing paragraph sentences (up to `overlap` tokens) to repeat in the next chunk."""
    if overlap <= 0 or not pieces or not pieces[-1].splittable:
        return []
    last = pieces[-1]
    sentences = _SENTENCE_END.split(last.text)
    tail: list[str] = []
    for sentence in reversed(sentences):
        if estimate_tokens(" ".join([sentence, *tail])) > overlap:
            break
        tail.insert(0, sentence)
    if not tail or (len(tail) == len(sentences) and len(pieces) == 1):
        return []  # nothing fits, or the overlap would repeat the whole chunk
    text = " ".join(tail)
    return [_Piece(text, estimate_tokens(text), last.page, last.group, True)]


def _pack(pieces: Sequence[_Piece], target: int, overlap: int) -> list[list[_Piece]]:
    chunks: list[list[_Piece]] = []
    current: list[_Piece] = []
    carried = 0  # leading pieces in `current` that are overlap from the previous chunk
    for piece in pieces:
        size = sum(p.tokens for p in current)
        if len(current) > carried and size + piece.tokens > target:
            chunks.append(current)
            current = _overlap_tail(current, overlap)
            carried = len(current)
        current.append(piece)
    if len(current) > carried:
        chunks.append(current)
    return chunks


# --- Public API ----------------------------------------------------------------------------


def chunk_document(
    document: ParsedDocument, *, target_tokens: int = 350, overlap_tokens: int = 50
) -> list[Chunk]:
    if target_tokens <= 0:
        raise ValueError("target_tokens must be positive")
    if not 0 <= overlap_tokens < target_tokens:
        raise ValueError("overlap_tokens must be at least 0 and below target_tokens")
    markdown = document.kind == "markdown"

    sections: list[tuple[str, _Heading | None, list[_Block]]] = []
    stack: list[_Heading] = []
    current_heading: _Heading | None = None
    blocks: list[_Block] = []

    def close_section() -> None:
        if blocks:
            path = PATH_SEPARATOR.join(h.title for h in stack)
            sections.append((path, current_heading, list(blocks)))

    for page in document.pages:
        for item in _parse_blocks(page.text, page.number, markdown):
            if isinstance(item, _Heading):
                close_section()
                blocks = []
                while stack and stack[-1].level >= item.level:
                    stack.pop()
                stack.append(item)
                current_heading = item
            else:
                blocks.append(item)
    close_section()

    chunks: list[Chunk] = []
    group = 0
    for path, heading, section_blocks in sections:
        pieces = _pieces(section_blocks, target_tokens, group)
        group += len(section_blocks) + 1
        if heading is not None:
            # Keep the heading line glued to its first piece.
            first = pieces[0]
            text = f"{heading.line}\n\n{first.text}"
            pieces[0] = _Piece(text, estimate_tokens(text), first.page, first.group, False)
        for packed in _pack(pieces, target_tokens, overlap_tokens):
            pages = [p.page for p in packed if p.page is not None]
            chunks.append(
                Chunk(
                    index=len(chunks),
                    text=_join(packed),
                    heading_path=path,
                    page_from=min(pages) if pages else None,
                    page_to=max(pages) if pages else None,
                )
            )
    return chunks
