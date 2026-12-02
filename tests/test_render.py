from base.hub.render import markdown

FILES = {"~/projects/x/README.md": "#files/work/home/projects/x/README.md"}


def test_bare_addresses_become_links_but_not_twice():
    html = markdown("Slides: https://claude.ai/artifact/abc. Also (https://x.y/z) and [the deck](https://a.b/c).")
    assert '<a href="https://claude.ai/artifact/abc" target="_blank" rel="noopener noreferrer">https://claude.ai/artifact/abc</a>.' in html
    assert '(<a href="https://x.y/z"' in html and "z</a>)" in html
    assert html.count("<a ") == 3
    assert '<a href="https://a.b/c" target="_blank" rel="noopener noreferrer">the deck</a>' in html


def test_paths_in_a_shared_folder_open_in_files():
    html = markdown("Note in `~/projects/x/README.md`, or ~/projects/x/README.md; not /etc/hosts nor and/or",
                    files=FILES.get)
    assert html.count('href="#files/work/home/projects/x/README.md"') == 2
    assert "<code>~/projects/x/README.md</code></a>" in html
    assert "/etc/hosts" in html and html.count("<a ") == 2


def test_no_link_to_anything_but_the_web_or_files():
    html = markdown("javascript:alert(1) and `file:///etc/passwd`")
    assert "<a " not in html


TREE = "#files/work/home/projects/x/"
SHARED = {"/Users/alex/projects/x/out/t.csv": TREE + "out/t.csv", "/Users/alex/a b.csv": TREE + "a%20b.csv",
          "out/": TREE + "out", "src/x.py": TREE + "src/x.py", "~/projects/x/README.md": TREE + "README.md"}


def test_a_link_made_to_a_file_opens_it_in_files():
    """[name](path) showed as is; its name to click, as in a README, the path
    whole, from ~, a file: address or relative to the folder of the session that wrote it, at a line or not."""
    asked = []

    def files(p):
        asked.append(p)
        return SHARED.get(p)

    html = markdown("[t.csv](/Users/alex/projects/x/out/t.csv), [same](file:///Users/alex/projects/x/out/t.csv), "
                    "[spaced](</Users/alex/a b.csv>), [day](out/), [code](src/x.py#L42), [notes](~/projects/x/README.md), "
                    "<file:///Users/alex/projects/x/out/t.csv>", files=files)
    assert '<a href="#files/work/home/projects/x/out/t.csv">t.csv</a>' in html
    assert '<a href="#files/work/home/projects/x/out/t.csv">same</a>' in html
    assert '<a href="#files/work/home/projects/x/a%20b.csv">spaced</a>' in html
    assert '<a href="#files/work/home/projects/x/out">day</a>' in html
    assert '<a href="#files/work/home/projects/x/src/x.py">code</a>' in html
    assert '<a href="#files/work/home/projects/x/README.md">notes</a>' in html
    assert '<a href="#files/work/home/projects/x/out/t.csv">file:///Users/alex/projects/x/out/t.csv</a>' in html
    assert "file:" not in html.replace(">file:///Users", "")  # no file: address left to click
    assert "/Users/alex/a b.csv" in asked and "out/" in asked and "src/x.py" in asked


def test_a_file_s_name_in_code_or_bare_at_a_line():
    html = markdown("See `src/x.py:42`, /Users/alex/projects/x/out/t.csv:12 and file:///Users/alex/projects/x/out/t.csv. "
                    "Not `km/s`, `and/or`, `uv run base join` nor `x.py`", files=SHARED.get)
    assert '<a href="#files/work/home/projects/x/src/x.py"><code>src/x.py:42</code></a>' in html
    assert '<a href="#files/work/home/projects/x/out/t.csv">/Users/alex/projects/x/out/t.csv:12</a>' in html
    assert '<a href="#files/work/home/projects/x/out/t.csv">file:///Users/alex/projects/x/out/t.csv</a>.' in html
    assert html.count("<a ") == 3


def test_a_link_to_a_file_nothing_opens_is_its_words_only():
    """Not shared, on another computer, or nowhere to read it from: no address into base's own site, nor file:."""
    html = markdown("[hosts](/etc/hosts), [far](file://server/share/x.txt), [rel](docs/a.md), [p](file:///etc/passwd)",
                    files=lambda p: None)
    assert "<a " not in html and "hosts, far, rel, p" in html
    html = markdown("[p](file:///etc/passwd) and [rel](docs/a.md)")  # no files given: a file: address opens nothing
    assert "<a " not in html.split(" and ")[0] and "p and" in html


def test_a_file_s_own_markdown_keeps_its_links_for_files_to_read():
    """Files reads a file's links from its own folder (files.js); a file: one or a file: image opens nothing."""
    html = markdown("[a](docs/a.md) [b](/top.md) [c](file:///Users/alex/x.md) ![i](file:///Users/alex/i.png) [d](#part)",
                    images=True)
    assert '<a href="docs/a.md">a</a>' in html and '<a href="/top.md">b</a>' in html and '<a href="#part">d</a>' in html
    assert "file:" not in html and " c " in html and " i " in html


def test_the_web_mail_and_the_page_s_parts_stay_links():
    html = markdown("[site](https://a.b/c) [mail](mailto:g@a.b) [task](#task/3) [js](javascript:alert(1)) "
                    "[data](data:text/html,x)", files=SHARED.get)
    assert '<a href="https://a.b/c" target="_blank" rel="noopener noreferrer">site</a>' in html
    assert '<a href="mailto:g@a.b" target="_blank" rel="noopener noreferrer">mail</a>' in html
    assert '<a href="#task/3">task</a>' in html
    assert "javascript:" not in html.replace("[js](javascript:alert(1))", "") and html.count("<a ") == 3


def test_a_file_at_a_line_is_no_address():
    html = markdown("[r](README.md:3) [t](tel:0123) [w](https://a.b:80/x)", files=lambda p: f"#files/w/h/{p}")
    assert '<a href="#files/w/h/README.md">r</a>' in html
    assert '<a href="tel:0123" target="_blank"' in html and '<a href="https://a.b:80/x" target="_blank"' in html
