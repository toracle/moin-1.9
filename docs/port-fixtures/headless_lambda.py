"""Installed HTTP API v2 fixture shared by SQLite and MinIO."""

from base64 import b64decode, b64encode
from http import HTTPStatus
from pathlib import Path
import sysconfig
from tempfile import TemporaryDirectory
from urllib.parse import quote, urlencode

from MoinMoin import wiki_lambda
from MoinMoin.wiki import AuthenticatedActor, Wiki
from MoinMoin.wiki_http import HttpResponse, WikiHttpApp
from MoinMoin.wiki_sessions import SQLiteSessionStore
from MoinMoin.wiki_sqlite import SQLiteStore


ORIGIN = "https://wiki.example"
MOUNT = "/wiki"
PAGE = "문서/첫 장"
CHILD = "Managers"
RAW_PAGE = "/pages/" + quote(PAGE, safe="/")
MEMBERS = {"manager", "reader", "outsider"}
FORM_HEADERS = {"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}


def can_edit(actor, *_):
    return actor.account_id == "manager"


def can_read(actor, name):
    return actor is not None and (
        actor.account_id == "manager" or actor.account_id == "reader" and name == PAGE
    )


def authenticate(account, password):
    if account in MEMBERS and password == "fixture password":
        return AuthenticatedActor(account, "fixture")
    return None


def seed(store):
    store.create_page(PAGE, "Earlier wiki body")
    store.commit_revision(PAGE, "= Current wiki body =\n<<Include(Managers)>>", 1,
                          actor=AuthenticatedActor("manager", "fixture"), comment="")
    store.create_page(CHILD, "Private manager fragment")


def event(method, path, *, query="", headers=None, cookies=None, body=None, encoded=False):
    result = {
        "version": "2.0",
        "requestContext": {"http": {"method": method}},
        "rawPath": path,
        "rawQueryString": query,
        "headers": headers or {},
        "body": body,
        "isBase64Encoded": encoded,
    }
    if cookies is not None:
        result["cookies"] = cookies
    return result


def invoke(handler, request, status):
    response = handler(request, None)
    assert response["statusCode"] == status, response
    assert response["headers"]["cache-control"] == "private, no-store"
    return response


def login(handler, account, *, encoded=False):
    form = urlencode({"account": account, "password": "fixture password"})
    if encoded:
        form = b64encode(form.encode("ascii")).decode("ascii")
    response = invoke(handler, event("POST", "/login", body=form, headers=FORM_HEADERS, encoded=encoded), 303)
    assert response["headers"]["location"] == MOUNT + RAW_PAGE
    assert "set-cookie" not in response["headers"]
    cookie, = response["cookies"]
    assert all(attr in cookie for attr in ("Secure", "HttpOnly", "SameSite=Lax", "Path=/wiki"))
    return cookie.partition(";")[0]


def verify(store_a, sessions_a, store_b, sessions_b):
    now = [100.0]

    def handler(store, sessions):
        application = WikiHttpApp(Wiki.from_store(store, may_read=can_read), authenticate, sessions,
                                 origin=ORIGIN, home_page=PAGE, script_root=MOUNT,
                                 clock=lambda: now[0], session_lifetime=5)
        return wiki_lambda.LambdaHttpApp(application)

    first = handler(store_a, sessions_a)
    second = handler(store_b, sessions_b)
    anonymous = invoke(second, event("GET", RAW_PAGE), 303)
    assert anonymous["headers"]["location"] == MOUNT + "/login"
    page = invoke(second, event("GET", "/login"), 200)
    assert 'action="/wiki/login"' in page["body"]

    manager = login(first, "manager", encoded=True)
    reader = login(second, "reader")
    outsider = login(first, "outsider")
    managers = invoke(second, event("GET", RAW_PAGE, cookies=["theme=plain", manager]), 200)
    readers = invoke(first, event("GET", RAW_PAGE, headers={"cookie": reader}), 200)
    assert "Current wiki body" in managers["body"] and "Current wiki body" in readers["body"]
    assert "Private manager fragment" in managers["body"] and "Private manager fragment" not in readers["body"]
    assert managers["isBase64Encoded"] is False
    assert "Current wiki body" not in invoke(second, event("GET", RAW_PAGE, cookies=[outsider]), 403)["body"]
    history = invoke(first, event("GET", RAW_PAGE, query="rev=1", cookies=[reader]), 200)
    assert "Earlier wiki body" in history["body"]
    invoke(second, event("GET", RAW_PAGE, query="rev=1&rev=2", cookies=[reader]), 400)
    invoke(second, event("GET", "/pages/%ZZ"), 400)
    invoke(second, event("GET", "/pages/%FF"), 400)
    invoke(second, event("POST", "/login", encoded=True, body="$", headers=FORM_HEADERS), 400)
    invoke(second, {**event("GET", RAW_PAGE), "version": "1.0"}, 400)
    invoke(second, {**event("GET", RAW_PAGE), "requestContext": []}, 400)

    signed_out = invoke(second, event("POST", "/logout", headers=FORM_HEADERS, cookies=[manager]), 303)
    assert "Max-Age=0" in signed_out["cookies"][0]
    invoke(first, event("GET", RAW_PAGE, cookies=[manager]), 303)
    now[0] += 5
    invoke(second, event("GET", RAW_PAGE, cookies=[reader]), 303)


def verify_binary():
    class BinaryApplication:
        def handle(self, method, path, query, *, headers, body):
            assert (method, path, query, headers["cookie"]) == ("POST", "/binary", "", "a=b; c=d")
            return HttpResponse(HTTPStatus.OK, (
                ("Content-Type", "application/octet-stream"),
                ("Set-Cookie", "first=value"),
                ("Set-Cookie", "second=value"),
            ), body)

    handler = wiki_lambda.LambdaHttpApp(BinaryApplication())
    for data in (b"plain ASCII is still binary", b"\x00\xff\x80"):
        response = handler(event("POST", "/binary", cookies=["a=b", "c=d"], encoded=True,
                                 body=b64encode(data).decode("ascii")), None)
        assert response["statusCode"] == 200
        assert response["isBase64Encoded"] is True and b64decode(response["body"]) == data
        assert response["cookies"] == ["first=value", "second=value"]


if __name__ == "__main__":
    assert Path(wiki_lambda.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    with TemporaryDirectory() as scratch:
        revisions = Path(scratch) / "revisions.sqlite"
        sessions = Path(scratch) / "sessions.sqlite"
        owner = SQLiteStore(revisions, may_update=can_edit)
        owner.initialize()
        seed(owner)
        SQLiteSessionStore(sessions).initialize()
        verify(SQLiteStore(revisions), SQLiteSessionStore(sessions),
               SQLiteStore(revisions), SQLiteSessionStore(sessions))
    verify_binary()
    print("Installed Lambda v2 payload, binary response, and shared SQLite sessions passed")
