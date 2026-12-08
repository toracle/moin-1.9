"""AWS HTTP API payload v2 transport for the optional wiki HTTP application."""

from base64 import b64decode, b64encode
from http import HTTPStatus
import re
from urllib.parse import unquote

from MoinMoin.wiki_http import HttpResponse, WikiHttpApp


_TOKEN = re.compile(r"[!#$%&'*+.^_`|~0-9A-Za-z-]+")
_INVALID_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")


def _request(event):
    if not isinstance(event, dict) or event.get("version") != "2.0":
        raise ValueError("expected HTTP API payload v2")
    method = event["requestContext"]["http"]["method"]
    raw_path = event["rawPath"]
    query = event["rawQueryString"]
    if not _TOKEN.fullmatch(method):
        raise ValueError("invalid HTTP method")
    if not raw_path.startswith("/") or _INVALID_ESCAPE.search(raw_path) or any(c in raw_path for c in "?#"):
        raise ValueError("invalid request path")
    path = unquote(raw_path, errors="strict")
    if not isinstance(query, str) or _CONTROL.search(path) or _CONTROL.search(query):
        raise ValueError("invalid request target")

    raw_headers = event.get("headers", {})
    if not isinstance(raw_headers, dict):
        raise ValueError("invalid headers")
    headers = {}
    for name, value in raw_headers.items():
        if not _TOKEN.fullmatch(name) or not isinstance(value, str) or _CONTROL.search(value):
            raise ValueError("invalid header")
        name = name.lower()
        if name in headers:
            raise ValueError("ambiguous header")
        headers[name] = value

    cookies = event.get("cookies")
    if cookies is not None:
        if not isinstance(cookies, list) or any(not isinstance(c, str) or _CONTROL.search(c) for c in cookies):
            raise ValueError("invalid cookies")
        headers["cookie"] = "; ".join(cookies)

    body = event.get("body")
    encoded = event.get("isBase64Encoded", False)
    if type(encoded) is not bool or (body is not None and not isinstance(body, str)):
        raise ValueError("invalid request body")
    raw_body = b64decode(body or "", validate=True) if encoded else (body or "").encode("utf-8")
    return method, path, query, headers, raw_body


def _proxy_response(response: HttpResponse):
    headers: dict[str, str] = {}
    cookies: list[str] = []
    for name, value in response.headers:
        name = name.lower()
        if name == "set-cookie":
            cookies.append(value)
        else:
            headers[name] = f"{headers[name]}, {value}" if name in headers else value

    encoded = bool(response.body) and not headers.get("content-type", "").lower().startswith("text/")
    if not encoded:
        try:
            body = response.body.decode("utf-8")
        except UnicodeDecodeError:
            encoded = True
    if encoded:
        body = b64encode(response.body).decode("ascii")

    result = {"statusCode": response.status.value, "headers": headers, "body": body, "isBase64Encoded": encoded}
    if cookies:
        result["cookies"] = cookies
    return result


class LambdaHttpApp:
    """Adapt an HTTP API v2 event using the integration-relative rawPath.

    Supply an app with script_root set to the browser-facing API mapping.
    API Gateway removes the mapping from rawPath before invoking Lambda.
    """

    def __init__(self, application: WikiHttpApp):
        self._application = application

    def __call__(self, event, context):
        try:
            method, path, query, headers, body = _request(event)
        except (AttributeError, KeyError, TypeError, ValueError):
            return _proxy_response(HttpResponse(HTTPStatus.BAD_REQUEST, (
                ("Cache-Control", "private, no-store"),
                ("Content-Type", "text/plain; charset=utf-8"),
            ), b"Invalid HTTP API event."))
        return _proxy_response(self._application.handle(method, path, query, headers=headers, body=body))
