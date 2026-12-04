"""app/ingest/html.py: a page's content as Markdown-like text, its links and noindex (#86)."""

from app.ingest.html import extract_page

URL = "https://site.example/treks/abc"

PAGE = """<!doctype html><html><head><title>ABC — Site</title>
<meta name="description" content="x"><style>.a{}</style><script>var x = "<p>no</p>";</script>
</head><body>
<a class="skip" href="#main">Skip to content</a>
<header class="site"><nav><a href="/">Home</a><a href="/about">About</a></nav></header>
<main id="main">
  <article>
    <header class="hero"><h1>Annapurna  Base Camp</h1>
      <ul><li>10 days</li><li>4,130 m</li></ul></header>
    <h2>Overview</h2>
    <p>The trek climbs   to the
       sanctuary.<br>It is popular.</p>
    <div aria-hidden="true">decorative</div>
    <p hidden>hidden text</p>
    <ul><li><p>Boots</p></li><li>Poles &amp; gloves</li></ul>
    <h2>Days</h2>
    <table><tr><th>Day</th><th>Route</th></tr>
      <tr><td>1</td><td><div>Kathmandu | Pokhara</div></td></tr></table>
    <form><label>Email</label><input name="e"><button>Send</button></form>
    <a href="/treks/ebc#days">EBC</a> <a href="mailto:x@y.z">mail</a> <a href="https://other.example/x">o</a>
  </article>
</main>
<footer class="site">© Yeti Ridge <a href="/privacy">Privacy</a></footer>
<button>Ask us anything</button>
</body></html>"""


def test_main_content_as_markdown() -> None:
    page = extract_page(PAGE, URL)
    assert page.title == "Annapurna Base Camp"
    assert page.text == (
        "# Annapurna Base Camp\n\n"
        "- 10 days\n"
        "- 4,130 m\n\n"
        "## Overview\n\n"
        "The trek climbs to the sanctuary. It is popular.\n"
        "- Boots\n"
        "- Poles & gloves\n\n"
        "## Days\n\n"
        "| Day | Route |\n"
        "|---|---|\n"
        "| 1 | Kathmandu / Pokhara |\n\n"
        "EBC mail o"
    )
    for absent in ("Skip to content", "Home", "decorative", "hidden text", "Email", "Send", "©"):
        assert absent not in page.text
    assert not page.noindex


def test_links_are_absolute_without_fragments_and_deduplicated() -> None:
    page = extract_page(PAGE, URL)
    assert page.links == [
        URL,  # the skip link (#main): the page itself
        "https://site.example/",
        "https://site.example/about",
        "https://site.example/treks/ebc",
        "https://other.example/x",  # kept here; the crawler drops other hosts
        "https://site.example/privacy",
    ]


def test_without_main_the_whole_body_counts_minus_site_chrome() -> None:
    html = (
        "<html><head><title> Plain  page </title></head><body>"
        "<header>Banner</header><h2>Hours</h2><p>Open daily.</p><footer>Foot</footer></body></html>"
    )
    page = extract_page(html, URL)
    assert page.title == "Plain page"  # no <h1>: the <title>
    assert page.text == "## Hours\n\nOpen daily."


def test_noindex_and_fallback_title() -> None:
    html = (
        '<html><head><meta name="ROBOTS" content="NOINDEX, follow"></head>'
        "<body><p>x</p></body></html>"
    )
    page = extract_page(html, URL)
    assert page.noindex
    assert page.title == URL


def test_badly_nested_html_does_not_lose_the_rest() -> None:
    html = "<main><p>One <b>two</p><p>Three</p><nav>menu</main><p>after</p>"
    page = extract_page(html, URL)
    assert "One two" in page.text and "Three" in page.text
    assert "menu" not in page.text
