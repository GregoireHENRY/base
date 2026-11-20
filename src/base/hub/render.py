"""Markdown to HTML for the browser: CommonMark with tables and strikethrough, raw HTML escaped (never passed
through), links checked by markdown-it (no javascript: and the like), images shown as links so a note or a message
never loads anything from elsewhere. A file's own Markdown (images=True) keeps its images: Files turns the ones
beside it into that computer's files, and anything from elsewhere into a link."""

from __future__ import annotations

from markdown_it import MarkdownIt

_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
_md.enable(["table", "strikethrough"])
_md.disable("image")
_md_file = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False})
_md_file.enable(["table", "strikethrough"])
# a message typed in a chat: each line break kept (Markdown alone would join the lines of a paragraph)
_md_chat = MarkdownIt("commonmark", {"html": False, "linkify": False, "typographer": False, "breaks": True})
_md_chat.enable(["table", "strikethrough"])
_md_chat.disable("image")


def markdown(text: str, images: bool = False, breaks: bool = False) -> str:
    return (_md_file if images else _md_chat if breaks else _md).render(text or "")


MARKDOWN = (".md", ".markdown", ".mdown", ".mkd")
