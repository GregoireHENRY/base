"""Markdown to HTML for the browser: CommonMark with tables and strikethrough, raw HTML escaped (never passed
through), links checked by markdown-it (no javascript: and the like), images shown as links so a note or a message
never loads anything from elsewhere. A file's own Markdown (images=True) keeps its images: Files turns the ones
beside it into that computer's files, and anything from elsewhere into a link."""

from __future__ import annotations

import re
from typing import Callable
from urllib.parse import unquote

from markdown_it import MarkdownIt
from markdown_it.common import normalize_url
from markdown_it.rules_core import StateCore
from markdown_it.token import Token

_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
_md.enable(["table", "strikethrough"])
_md.disable("image")
_md_file = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
_md_file.enable(["table", "strikethrough"])
# a message typed in a chat: each line break kept (Markdown alone would join the lines of a paragraph)
_md_chat = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False, "breaks": True})
_md_chat.enable(["table", "strikethrough"])
_md_chat.disable("image")


# Links in a task's text, its comments and chats (to reach from a task the notes and slides its agent made): a bare
# http(s) address becomes a link, and a file's path (bare or in `code`) one to Files when it lies in a folder its
# computer shares. Never inside a link already made.
# A link made in Markdown to a file opens it in Files too, as in a README (names of files and folders to click in
# replies): [name](/Users/alex/x.csv), (~/x), (file:///...), or (out/x.csv) read from the folder of the session that
# wrote it. One that nothing opens is its words only, never an address on base's own site.
_URL = re.compile(r"https?://[^\s<>\"'`]+")
_FILE = re.compile(r"(?<![\w.+-])file:/[^\s<>\"'`]+")  # not in profile:/x
_PATH = re.compile(r"(?<![\w.:/~-])(?:~/|/|[A-Za-z]:[\\/])[^\s<>\"'`()\[\]]*[^\s<>\"'`()\[\].,;:!?]")
_ANY = re.compile(f"{_URL.pattern}|{_FILE.pattern}|{_PATH.pattern}")
# a path relative to that folder, in `code` as agents name their files (src/x.py:42, out/day/): a folder in it, and a
# file's extension or a / at its end, so that km/s or and/or stay as they are
_REL = re.compile(r"(?:[\w.@+-]+/)+(?:[\w@+-][\w.@+-]*\.\w{1,10})?(?::\d+(?::\d+)?(?:-\d+)?)?")
_LINES = re.compile(r":\d+(?::\d+)?(?:-\d+)?$")  # x.py:42, x.py:42:7, x.py:42-50: the file, Files opens it at its top
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*:")
_DRIVE = re.compile(r"[A-Za-z]:[\\/]")
_EXT = re.compile(r"\.\w{1,10}$")
_FILE_URL = re.compile(r"file:(?://([^/?#]*))?(/[^?#]*)?(?:[?#].*)?", re.I | re.S)


def _url_end(u: str) -> str:
    u = u.rstrip(".,;:!?'\"")
    while u.endswith(")") and u.count(")") > u.count("("):  # (see https://x.y/z) keeps its own bracket
        u = u[:-1].rstrip(".,;:!?")
    return u


def _local(href: str) -> str | None:
    """The file an address names on a computer (whole, from ~, or relative to a folder), without its #part or line;
    None for an address of the web, a mail, or a part of the page (#...)."""
    h = href.strip()
    if h[:5].lower() == "file:":
        m = _FILE_URL.fullmatch(h)
        if not m or not m.group(2) or (m.group(1) or "localhost").lower() != "localhost":
            return None  # file://server/share/x: on no computer of base's
        p = unquote(m.group(2))
        p = p[1:] if _DRIVE.match(p[1:]) else p  # file:///C:/x
    else:
        if h.startswith(("#", "?", "//")):
            return None
        p = unquote(re.split(r"[?#]", h, maxsplit=1)[0])
        q = _LINES.sub("", p)
        if _SCHEME.match(p) and not _DRIVE.match(p) and (q == p or _SCHEME.match(q) or not _EXT.search(q)):
            return None  # mailto:, tel:, https:... (x.py:42 is a file at a line)
    return _LINES.sub("", p) or None


def _href(state: StateCore, found: str, code: bool = False) -> str | None:
    if _URL.fullmatch(found):
        href = state.md.normalizeLink(found)
        return href if state.md.validateLink(href) else None
    files = state.env.get("files")
    if not files or not (_FILE.fullmatch(found) or _PATH.fullmatch(found) or (code and _REL.fullmatch(found))):
        return None
    path = _local(found)
    return files(path) if path else None


def _relink(a: Token, files: Callable[[str], str | None] | None) -> bool:
    """A link made in Markdown: to a file, made Files' link to it, or False (its words only) when nothing opens it;
    to the web, opened beside base, as a bare address is."""
    href = str(a.attrGet("href") or "")
    path = _local(href)
    if href[:5].lower() == "file:" and (path is None or files is None):
        return False  # a page opens nothing at a file: address
    if path is None:
        if not href.startswith("#"):
            a.attrs.update({"target": "_blank", "rel": "noopener noreferrer"})
        return True
    if files is None:  # a file's own Markdown: Files reads its links from the file's folder
        return True
    to = files(path)
    if to:
        a.attrSet("href", to)
    return bool(to)


def _link(state: StateCore, href: str, text: str, inner: Token | None = None) -> list[Token]:
    a = Token("link_open", "a", 1)
    a.attrs = {"href": href}
    if not href.startswith("#"):
        a.attrs.update({"target": "_blank", "rel": "noopener noreferrer"})
    if inner is None:
        inner = Token("text", "", 0)
        inner.content = text
    return [a, inner, Token("link_close", "a", -1)]


def _autolink(state: StateCore) -> None:
    files = state.env.get("files")
    for block in state.tokens:
        if block.type != "inline" or not block.children:
            continue
        out, depth, drop = [], 0, False
        for t in block.children:
            if t.type == "image" and str(t.attrGet("src") or "")[:5].lower() == "file:":
                out.append(_text(t.content))  # a page loads nothing from a computer's disk
                continue
            if t.type == "link_open":
                depth += 1
                drop = not _relink(t, files)
                if not drop:
                    out.append(t)
                continue
            if t.type == "link_close":
                depth -= 1
                if not drop:
                    out.append(t)
                drop = False
                continue
            if depth or t.type not in ("text", "code_inline"):
                out.append(t)
                continue
            if t.type == "code_inline":
                code = t.content.strip()
                found = _url_end(code) if _URL.fullmatch(code) or _FILE.fullmatch(code) else code
                href = _href(state, found, code=True) if found == code else None
                out.extend(_link(state, href, "", t) if href else [t])
                continue
            text, at = t.content, 0
            for m in _ANY.finditer(text):
                found = _url_end(m.group()) if _URL.match(m.group()) or _FILE.match(m.group()) else m.group()
                href = _href(state, found)
                if not href:
                    continue
                if m.start() > at:
                    out.append(_text(text[at:m.start()]))
                out.extend(_link(state, href, found))
                at = m.start() + len(found)
            if at == 0:
                out.append(t)
            elif at < len(text):
                out.append(_text(text[at:]))
        block.children = out


def _text(s: str) -> Token:
    t = Token("text", "", 0)
    t.content = s
    return t


def _valid(url: str) -> bool:
    """markdown-it's check of an address (no javascript: and the like), but a file: one passes: _autolink makes it
    Files' link to the file, or its words only."""
    return url.strip().lower().startswith("file:") or normalize_url.validateLink(url)


for _m in (_md, _md_chat, _md_file):
    _m.validateLink = _valid  # type: ignore[method-assign]
    _m.core.ruler.push("autolink", _autolink)


def markdown(text: str, images: bool = False, breaks: bool = False, files: Callable[[str], str | None] | None = None) -> str:
    """files: the Files link of a path written in the text, whole, from ~ or relative as written (None when it lies in
    no shared folder)."""
    return (_md_file if images else _md_chat if breaks else _md).render(text or "", {"files": files} if files else {})


MARKDOWN = (".md", ".markdown", ".mdown", ".mkd")
