"""Render a small Moin markup profile through an approved revision reader."""

from collections.abc import Callable
from html import escape
import re
from urllib.parse import quote, urlsplit

from MoinMoin.wiki import ReadDenied, Revision, RevisionNotFound


_HEADING = re.compile(r"(={1,5})[ \t]+(.+?)[ \t]+\1")
_LINK = re.compile(r"\[\[([^\[\]|]+)(?:\|([^\[\]]*))?\]\]")
_INCLUDE = re.compile(r"<<Include\(([^(),<>]+)\)>>")
_DIRECTIVE = re.compile(r"#(?:#|[a-z][\w-]*(?:\s|$))", re.IGNORECASE)
_UNSAFE_URL_CHAR = re.compile(r"[\x00-\x20\x7f\\]")
_UNSAFE_PAGE_CHAR = re.compile(r"[\x00-\x1f\x7f\\]")
_MAX_DEPTH = 8
_MAX_INCLUDES = 32


def _local_url(value):
    return value.startswith("/") and not value.startswith("//") and not _UNSAFE_URL_CHAR.search(value)


def _named_page(value):
    return (all(segment not in {"", ".", ".."} for segment in value.split("/"))
            and not _UNSAFE_PAGE_CHAR.search(value))


class RevisionHtmlRenderer:
    """Render headings, paragraphs, bracketed links and whole-line named includes.

    Pass a policy-checking reader such as ``wiki.read_revision``. Includes
    select current revisions with the root's actor. A denied, missing, cyclic
    or over-limit include is omitted. Processing instructions are hidden.
    Other markup remains escaped text. An optional ``page_url`` maps wiki
    names to same-origin URLs, including any mount prefix. An optional
    ``attachment_url`` maps a filename relative to the current rendered page.
    """

    def __init__(self, read_revision: Callable[..., Revision], *, script_root: str = "",
                 page_url: Callable[[str], str] | None = None,
                 attachment_url: Callable[[str, str], str | None] | None = None):
        if script_root and (not _local_url(script_root) or "?" in script_root or "#" in script_root):
            raise ValueError("expected a same-origin wiki mount path")
        self._read_revision = read_revision
        self._script_root = script_root.rstrip("/")
        self._page_url = page_url
        self._attachment_url = attachment_url

    def __call__(self, page_name: str, revision: Revision, *, actor: object) -> str:
        output: list[str] = []
        self._render(revision.text, actor, (page_name,), output, _MAX_INCLUDES)
        return "\n".join(output)

    def _href(self, target, page):
        if target.startswith("attachment:") and self._attachment_url is not None:
            href = self._attachment_url(page, target.removeprefix("attachment:"))
            return href if href and _local_url(href) else None
        try:
            url = urlsplit(target)
            if url.scheme or url.netloc or target.startswith(("/", "\\")):
                if url.scheme in {"http", "https"} and url.hostname and not _UNSAFE_URL_CHAR.search(target):
                    return target
                return None
        except ValueError:
            return None

        name, separator, anchor = target.partition("#")
        fragment = separator + quote(anchor, safe="")
        if not name:
            return fragment or None
        if not _named_page(name):
            return None
        href = self._page_url(name) if self._page_url else self._script_root + "/" + quote(name, safe="/")
        return href + fragment if _local_url(href) else None

    def _inline(self, line, page):
        result = []
        end = 0
        for match in _LINK.finditer(line):
            result.append(escape(line[end:match.start()]))
            target, label = match.groups()
            href = self._href(target.strip(), page)
            visible = escape(label if label is not None else target)
            result.append(f'<a href="{escape(href)}">{visible}</a>' if href else visible)
            end = match.end()
        result.append(escape(line[end:]))
        return "".join(result)

    def _render(self, text, actor, pages, output, remaining):
        paragraphs = []

        def flush():
            if paragraphs:
                output.append("<p>" + "\n".join(paragraphs) + "</p>")
                paragraphs.clear()

        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or _DIRECTIVE.match(line):
                flush()
                continue
            heading = _HEADING.fullmatch(line)
            include = _INCLUDE.fullmatch(line)
            if heading:
                flush()
                level = len(heading[1])
                output.append(f"<h{level}>{self._inline(heading[2], pages[-1])}</h{level}>")
            elif include:
                flush()
                name = include[1].strip()
                if not remaining or len(pages) >= _MAX_DEPTH or name in pages or not _named_page(name):
                    continue
                remaining -= 1
                try:
                    revision = self._read_revision(name, actor=actor)
                except (ReadDenied, RevisionNotFound):
                    continue
                remaining = self._render(revision.text, actor, (*pages, name), output, remaining)
            else:
                paragraphs.append(self._inline(line, pages[-1]))
        flush()
        return remaining
