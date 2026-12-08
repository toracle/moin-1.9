"""Optional browser application for an injected wiki, authenticator and session store."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from hashlib import sha256
from html import escape
from http import HTTPStatus
from http.cookies import CookieError, SimpleCookie
import logging
import re
import secrets
import time
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from MoinMoin.wiki import (
    AuthenticatedActor, ReadDenied, RevisionConflict, RevisionNotFound, SaveRejected, Wiki,
    WriteDenied, WriteIndeterminate,
)
from MoinMoin.wiki_attachments import (
    AttachmentNotFound, AttachmentReader, AttachmentStore, AttachmentTooLarge, valid_attachment_name,
)
from MoinMoin.wiki_fragment import RevisionHtmlRenderer
from MoinMoin.wiki_sessions import Session, SessionStore


_LOG = logging.getLogger(__name__)
_MAX_BODY = 64 * 1024
_SESSION_TOKEN = re.compile(r"[0-9a-f]{64}")
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f\\]")
_SCRIPT_ROOT = re.compile(r"(?:/[A-Za-z0-9._~-]+)*")
_REVISION_NUMBER = re.compile(r"[1-9][0-9]{0,18}")
_RESPONSE_HEADERS = (
    ("Cache-Control", "private, no-store"),
    ("X-Content-Type-Options", "nosniff"),
    ("Content-Security-Policy", "default-src 'none'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
    ("Referrer-Policy", "no-referrer"),
)


@dataclass(frozen=True)
class HttpResponse:
    status: HTTPStatus
    headers: tuple[tuple[str, str], ...]
    body: bytes


def _html(status: HTTPStatus, body: str, *headers: tuple[str, str]) -> HttpResponse:
    page = f'<!doctype html><html lang="en"><meta charset="utf-8"><title>Wiki</title><body>{body}</body></html>'
    return HttpResponse(status, (
        *_RESPONSE_HEADERS, ("Content-Type", "text/html; charset=utf-8"), *headers,
    ), page.encode("utf-8"))


def _valid_name(name: str) -> bool:
    return all(part not in {"", ".", ".."} for part in name.split("/")) and not _UNSAFE_NAME.search(name)


class WikiHttpApp:
    """Serve ordinary page reads and opt-in edits with caller-owned credentials.

    The trusted `authenticate(account, password)` callback returns a verified
    actor or None and is responsible for credential verification and rate limiting.
    `handle` receives the decoded Unicode path relative to the mount, a raw
    query string, lower-case header names, and the decoded transport body bytes.
    WSGI servers set SCRIPT_NAME and strip it from PATH_INFO when mounting the app.
    """

    def __init__(
        self, wiki: Wiki, authenticate: Callable[[str, str], AuthenticatedActor | None],
        sessions: SessionStore, *, origin: str, home_page: str, script_root: str = "",
        session_lifetime: int = 3600, clock: Callable[[], float] = time.time, allow_edits: bool = False,
        attachment_store: AttachmentStore | None = None,
    ):
        parsed = urlsplit(origin)
        secure = parsed.scheme == "https"
        loopback = parsed.scheme == "http" and parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if (not (secure or loopback) or not parsed.hostname or parsed.username is not None
                or origin != f"{parsed.scheme}://{parsed.netloc}"):
            raise ValueError("expected an HTTPS origin or an HTTP loopback origin")
        if not _SCRIPT_ROOT.fullmatch(script_root) or (script_root and not _valid_name(script_root[1:])):
            raise ValueError("expected an absolute script root without a trailing slash")
        if not _valid_name(home_page) or type(session_lifetime) is not int or session_lifetime < 1:
            raise ValueError("expected a valid home page and a positive session lifetime")
        self._wiki = wiki
        self._authenticate = authenticate
        self._sessions = sessions
        self._origin = origin
        self._script_root = script_root
        self._home = self.page_url(home_page)
        self._cookie_name = "__Secure-moin_session" if secure else "moin_session"
        self._secure_cookie = secure
        self._session_lifetime = session_lifetime
        self._clock = clock
        self._allow_edits = allow_edits
        self._attachments = AttachmentReader(wiki, attachment_store) if attachment_store is not None else None
        self._renderer = RevisionHtmlRenderer(
            wiki.read_revision, page_url=self.page_url,
            attachment_url=self._attachment_url if self._attachments is not None else None,
        )

    def page_url(self, name: str) -> str:
        return self._script_root + "/pages/" + quote(name, safe="/")

    def _attachment_url(self, page: str, name: str) -> str | None:
        if not valid_attachment_name(name):
            return None
        return self._script_root + "/attachments/" + quote(page, safe="/") + "?" + urlencode({"name": name})

    def _edit_url(self, name: str) -> str:
        return self._script_root + "/edit/" + quote(name, safe="/")

    def handle(
        self, method: str, path: str, query_string: str = "", *,
        headers: Mapping[str, str] | None = None, body: bytes = b"",
    ) -> HttpResponse:
        headers = {} if headers is None else headers
        if len(body) > _MAX_BODY:
            return _html(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body is too large.")
        if method == "POST" and headers.get("origin") != self._origin:
            return _html(HTTPStatus.FORBIDDEN, "Request origin is not allowed.")
        try:
            return self._dispatch(method, path, query_string, headers, body)
        except Exception as error:
            _LOG.error("Wiki request failed (%s)", type(error).__name__)
            return _html(HTTPStatus.SERVICE_UNAVAILABLE, "Wiki temporarily unavailable.")

    def __call__(self, environ, start_response):
        method = environ["REQUEST_METHOD"]
        try:
            path = environ["PATH_INFO"].encode("latin-1").decode("utf-8")
            length = int(environ.get("CONTENT_LENGTH") or 0)
        except ValueError:
            length = -1
        if length < 0:
            response = _html(HTTPStatus.BAD_REQUEST, "Invalid request.")
        elif length > _MAX_BODY:
            response = _html(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request body is too large.")
        else:
            headers = {key[5:].replace("_", "-").lower(): value
                       for key, value in environ.items() if key.startswith("HTTP_")}
            headers["content-type"] = environ.get("CONTENT_TYPE", "")
            body = environ["wsgi.input"].read(length)
            if len(body) == length:
                response = self.handle(method, path, environ.get("QUERY_STRING", ""), headers=headers, body=body)
            else:
                response = _html(HTTPStatus.BAD_REQUEST, "Incomplete request body.")
        start_response(f"{response.status.value} {response.status.phrase}",
                       [*response.headers, ("Content-Length", str(len(response.body)))])
        return [response.body]

    def _dispatch(self, method, path, query_string, headers, body):
        if path == "/login":
            if method == "GET":
                return self._login_form()
            if method == "POST":
                return self._login(headers, body)
            return self._method_not_allowed("GET, POST")
        if path == "/logout":
            if method == "POST":
                return self._logout(headers)
            return self._method_not_allowed("POST")
        if path == "/":
            return self._redirect(self._home) if method == "GET" else self._method_not_allowed("GET")
        if self._attachments is not None and path.startswith("/attachments/") and _valid_name(path[13:]):
            if method != "GET":
                return self._method_not_allowed("GET")
            return self._download(self._attachments, path[13:], query_string, headers)
        if self._allow_edits and path.startswith("/edit/") and _valid_name(path[6:]):
            return self._edit(method, path[6:], headers, body)
        if not path.startswith("/pages/") or not _valid_name(path[7:]):
            return _html(HTTPStatus.NOT_FOUND, "Page not found.")
        if method != "GET":
            return self._method_not_allowed("GET")
        try:
            query = parse_qs(query_string, keep_blank_values=True, errors="strict", max_num_fields=16)
            revision, = query.get("rev", (None,))
            if revision is not None and not _REVISION_NUMBER.fullmatch(revision):
                raise ValueError("invalid revision")
        except ValueError:
            return _html(HTTPStatus.BAD_REQUEST, "Invalid revision.")
        return self._read(path[7:], int(revision) if revision is not None else None, headers)

    def _download(self, attachments: AttachmentReader, page: str, query_string: str, headers) -> HttpResponse:
        try:
            query = parse_qs(query_string, errors="strict", max_num_fields=1)
            name, = query["name"]
        except (KeyError, ValueError):
            return _html(HTTPStatus.NOT_FOUND, "Attachment not found.")
        actor = self._actor(headers)
        try:
            data = attachments.read(page, name, actor=actor)
        except ReadDenied:
            if actor is None:
                return self._redirect(self._script_root + "/login")
            return _html(HTTPStatus.FORBIDDEN, "Page access denied.")
        except (AttachmentNotFound, RevisionNotFound):
            return _html(HTTPStatus.NOT_FOUND, "Attachment not found.")
        except AttachmentTooLarge:
            return _html(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Attachment is too large.")
        disposition = "attachment; filename*=UTF-8''" + quote(name, safe="")
        return HttpResponse(HTTPStatus.OK, (
            *_RESPONSE_HEADERS,
            ("Content-Type", "application/octet-stream"),
            ("Content-Disposition", disposition),
        ), data)

    def _read(self, name, revision, headers) -> HttpResponse:
        actor = self._actor(headers)
        try:
            html = self._wiki.render_revision(name, revision, actor=actor, renderer=self._renderer)
        except ReadDenied:
            if actor is None:
                return self._redirect(self._script_root + "/login")
            return _html(HTTPStatus.FORBIDDEN, "Page access denied.")
        except RevisionNotFound:
            return _html(HTTPStatus.NOT_FOUND, "Page not found.")
        if actor is not None:
            if self._allow_edits and revision is None:
                html += f'<p><a href="{escape(self._edit_url(name))}">Edit page</a></p>'
            logout = escape(self._script_root + "/logout", quote=True)
            html += f'<form method="post" action="{logout}"><button>Sign out</button></form>'
        return _html(HTTPStatus.OK, html)

    def _edit(self, method, name, headers, body) -> HttpResponse:
        if method not in {"GET", "POST"}:
            return self._method_not_allowed("GET, POST")
        actor = self._actor(headers)
        if actor is None:
            return self._redirect(self._script_root + "/login")
        try:
            revision = self._wiki.read_revision(name, actor=actor)
        except ReadDenied:
            return _html(HTTPStatus.FORBIDDEN, "Page access denied.")
        except RevisionNotFound:
            return _html(HTTPStatus.NOT_FOUND, "Page not found.")

        if method == "GET":
            # HTML consumes the first newline after the opening textarea tag.
            return _html(HTTPStatus.OK, (
                '<h1>Edit page</h1>'
                f'<form method="post" action="{escape(self._edit_url(name))}">'
                f'<input type="hidden" name="revision" value="{revision.number}">'
                f'<label>Wiki source <textarea name="text" rows="20" cols="80">\n{escape(revision.text)}</textarea></label>'
                '<button>Save page</button></form>'
            ))
        return self._save(name, actor, headers, body)

    def _save(self, name, actor, headers, body) -> HttpResponse:
        if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/x-www-form-urlencoded":
            return _html(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected a page edit form.")
        try:
            fields = parse_qs(body.decode("utf-8"), keep_blank_values=True, errors="strict", max_num_fields=2)
            expected, = fields["revision"]
            source, = fields["text"]
            if not _REVISION_NUMBER.fullmatch(expected):
                raise ValueError("invalid revision")
        except (KeyError, ValueError):
            return _html(HTTPStatus.BAD_REQUEST, "Invalid page edit form.")

        source = source.replace("\r\n", "\n").replace("\r", "\n")
        location = self.page_url(name)
        latest = f'<p><a href="{escape(location)}">Open the latest revision</a></p>'
        try:
            self._wiki.update_revision(name, source, expected_revision=int(expected), actor=actor)
        except WriteDenied:
            return _html(HTTPStatus.FORBIDDEN, "Page edit denied.")
        except RevisionConflict:
            return _html(HTTPStatus.CONFLICT, "<p>The page changed while you were editing.</p>" + latest)
        except SaveRejected:
            return _html(HTTPStatus.UNPROCESSABLE_ENTITY, "The edit was rejected.")
        except WriteIndeterminate:
            return _html(HTTPStatus.SERVICE_UNAVAILABLE, (
                "<p>The save could not be confirmed. Check the latest revision before submitting again.</p>" + latest
            ))
        return self._redirect(location)

    def _actor(self, headers) -> AuthenticatedActor | None:
        digest = self._session_digest(headers)
        session = self._sessions.get(digest) if digest else None
        return session.actor if session and self._clock() < session.expires_at else None

    def _login_form(self, status=HTTPStatus.OK) -> HttpResponse:
        action = escape(self._script_root + "/login", quote=True)
        message = "<p>Sign-in failed.</p>" if status == HTTPStatus.UNAUTHORIZED else ""
        return _html(status, message + (
            f'<form method="post" action="{action}">'
            '<label>Account <input name="account" autocomplete="username" required></label>'
            '<label>Password <input name="password" type="password" autocomplete="current-password" required></label>'
            '<button>Sign in</button></form>'
        ))

    def _login(self, headers, body) -> HttpResponse:
        if headers.get("content-type", "").partition(";")[0].strip().lower() != "application/x-www-form-urlencoded":
            return _html(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "Expected a login form.")
        try:
            fields = parse_qs(body.decode("utf-8"), errors="strict", max_num_fields=2)
            account, = fields["account"]
            password, = fields["password"]
        except (KeyError, ValueError):
            return _html(HTTPStatus.BAD_REQUEST, "Invalid login form.")
        actor = self._authenticate(account, password)
        if actor is None:
            return self._login_form(HTTPStatus.UNAUTHORIZED)
        previous = self._session_digest(headers)
        if previous:
            self._sessions.delete(previous)
        token = secrets.token_hex(32)
        self._sessions.create(self._digest(token), Session(actor, int(self._clock()) + self._session_lifetime))
        return self._redirect(self._home, ("Set-Cookie", self._cookie(token, self._session_lifetime)))

    def _logout(self, headers) -> HttpResponse:
        digest = self._session_digest(headers)
        if digest:
            self._sessions.delete(digest)
        return self._redirect(self._script_root + "/login", ("Set-Cookie", self._cookie("", 0)))

    def _session_digest(self, headers) -> str | None:
        cookies = SimpleCookie()
        try:
            cookies.load(headers.get("cookie", ""))
        except CookieError:
            return None
        cookie = cookies.get(self._cookie_name)
        if cookie and _SESSION_TOKEN.fullmatch(cookie.value):
            return self._digest(cookie.value)
        return None

    @staticmethod
    def _digest(token: str) -> str:
        return sha256(b"moin-http-session\0" + token.encode("ascii")).hexdigest()

    def _cookie(self, token: str, max_age: int) -> str:
        cookie = SimpleCookie()
        cookie[self._cookie_name] = token
        morsel = cookie[self._cookie_name]
        morsel["path"] = self._script_root or "/"
        morsel["max-age"] = max_age
        morsel["httponly"] = True
        morsel["secure"] = self._secure_cookie
        morsel["samesite"] = "Lax"
        return morsel.OutputString()

    @staticmethod
    def _redirect(location: str, *headers: tuple[str, str]) -> HttpResponse:
        return _html(HTTPStatus.SEE_OTHER, "", ("Location", location), *headers)

    @staticmethod
    def _method_not_allowed(methods: str) -> HttpResponse:
        return _html(HTTPStatus.METHOD_NOT_ALLOWED, "Method not allowed.", ("Allow", methods))
