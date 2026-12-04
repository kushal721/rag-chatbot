"""A web page's HTML -> Markdown-like text for the chunker, plus its links (#86). Pure.

Only the content is kept: `<main>` when the page has one, never menus, headers, footers, forms,
scripts or hidden elements, so text repeated on every page doesn't crowd search. Headings become
`#` lines and tables `|` rows, which the heading-aware chunker keeps together.
"""

from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urldefrag, urljoin

SKIP = frozenset(
    {
        "script",
        "style",
        "noscript",
        "template",
        "svg",
        "nav",
        "header",
        "footer",
        "form",
        "button",
        "select",
        "textarea",
        "iframe",
        "dialog",
        "head",
    }
)
VOID = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "wbr"}
)
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
BLOCKS = frozenset({"p", "div", "section", "article", "li", "dt", "dd", "blockquote", "pre", "tr"})


@dataclass
class ExtractedPage:
    title: str
    text: str  # Markdown-like: `# heading` lines, `- ` list items, `| a | b |` table rows
    links: list[str] = field(default_factory=list)  # absolute, without #fragment
    noindex: bool = False


class _Parser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []  # (tag, hidden)
        self.skip_depth = 0
        self.main_depth = 0
        self.saw_main = False
        self.lines: list[tuple[bool, str]] = []  # (inside <main>, line)
        self.buffer: list[str] = []
        self.prefix = ""
        self.cells: list[str] | None = None
        self.table_rows = 0
        self.title: list[str] = []
        self.in_title = False
        self.h1: list[str] = []
        self.in_h1 = False
        self.links: list[str] = []
        self.noindex = False

    # --- helpers ---------------------------------------------------------------------------

    def _flush(self) -> None:
        text = " ".join("".join(self.buffer).split())
        self.buffer = []
        if text:  # a prefix waits for its text (`<li><p>text</p></li>` is one item)
            self.lines.append((self.main_depth > 0, f"{self.prefix}{text}"))
            self.prefix = ""

    # --- HTMLParser ------------------------------------------------------------------------

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k: (v or "") for k, v in attrs}
        if tag == "meta" and a.get("name", "").lower() == "robots":
            self.noindex = self.noindex or "noindex" in a.get("content", "").lower()
        if tag == "title":
            self.in_title = True
        if tag == "a" and a.get("href"):
            self.links.append(a["href"])
        if tag in VOID:
            if tag == "br" and self.skip_depth == 0:
                self.buffer.append(" ")
            return
        # A <header>/<footer> inside <main> or <article> is the page's own (title, key facts);
        # outside, it is the site's banner or footer.
        page_part = tag in {"header", "footer"} and (
            self.main_depth > 0 or any(t == "article" for t, _ in self.stack)
        )
        hidden = (
            (tag in SKIP and not page_part)
            or "hidden" in a
            or a.get("aria-hidden", "").lower() == "true"
            or a.get("role", "").lower() in {"navigation", "banner", "contentinfo", "dialog"}
        )
        self.stack.append((tag, hidden))
        if hidden:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag == "main":
            self._flush()  # text before <main> stays outside it
            self.main_depth += 1
            self.saw_main = True
        if self.cells is not None and tag not in {"td", "th", "tr"}:
            return  # inside a table cell: its text stays in the cell
        if tag in HEADINGS:
            self._flush()
            self.prefix = "#" * HEADINGS[tag] + " "
            if tag == "h1":
                self.in_h1 = True
        elif tag == "li":
            self._flush()
            self.prefix = "- "
        elif tag == "table":
            self._flush()
            self.table_rows = 0
        elif tag == "tr":
            self._flush()
            self.cells = []
        elif tag in {"td", "th"} and self.cells is not None:
            self.buffer = []
        elif tag in BLOCKS:
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag == "title":
            self.in_title = False
        if tag in VOID:
            return
        # Close up to the matching tag (HTML in the wild isn't always well nested).
        while self.stack:
            open_tag, hidden = self.stack.pop()
            if hidden:
                self.skip_depth -= 1
            elif self.skip_depth == 0:
                self._close(open_tag)
            if open_tag == tag:
                break

    def _close(self, tag: str) -> None:
        if self.cells is not None and tag not in {"td", "th", "tr", "main"}:
            return
        if tag in {"td", "th"} and self.cells is not None:
            self.cells.append(" ".join("".join(self.buffer).split()).replace("|", "/"))
            self.buffer = []
        elif tag == "tr" and self.cells is not None:
            if any(self.cells):
                row = "| " + " | ".join(self.cells) + " |"
                self.lines.append((self.main_depth > 0, row))
                if self.table_rows == 0:
                    sep = "|" + "|".join("---" for _ in self.cells) + "|"
                    self.lines.append((self.main_depth > 0, sep))
                self.table_rows += 1
            self.cells = None
        elif tag == "table":
            self.lines.append((self.main_depth > 0, ""))
        elif tag in HEADINGS or tag in BLOCKS:
            self._flush()
            if tag == "h1":
                self.in_h1 = False
        if tag == "main":
            self._flush()
            self.main_depth -= 1

    def handle_data(self, data: str) -> None:
        if self.in_title:
            self.title.append(data)
        if self.skip_depth:
            return
        if self.in_h1:
            self.h1.append(data)
        self.buffer.append(data)


def _clean(text: str) -> str:
    return " ".join(text.split())


def extract_page(html: str, url: str) -> ExtractedPage:
    """The page's title, content text, same-document-free links and robots `noindex`."""
    parser = _Parser()
    parser.feed(html)
    parser.close()
    parser._flush()
    lines = [line for inside, line in parser.lines if inside or not parser.saw_main]
    text_lines: list[str] = []
    for line in lines:
        if line == "" and (not text_lines or text_lines[-1] == ""):
            continue
        text_lines.append(line)
    text = "\n".join(text_lines).strip()
    # Paragraph breaks around headings help the chunker and the reader.
    text = "\n".join(
        f"\n{line}\n" if line.startswith("#") else line for line in text.split("\n")
    ).strip()
    title = _clean("".join(parser.h1)) or _clean("".join(parser.title)) or url
    links = []
    for href in parser.links:
        absolute, _ = urldefrag(urljoin(url, href.strip()))
        if absolute.startswith(("http://", "https://")) and absolute not in links:
            links.append(absolute)
    return ExtractedPage(title=title[:200], text=text, links=links, noindex=parser.noindex)
