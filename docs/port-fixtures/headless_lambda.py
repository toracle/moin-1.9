"""Installed HTTP API v2 fixture shared by SQLite and MinIO."""

from base64 import b64decode, b64encode
from concurrent.futures import ThreadPoolExecutor
from http import HTTPStatus
from pathlib import Path
import sysconfig
from tempfile import TemporaryDirectory
from threading import Barrier
from urllib.parse import quote, urlencode

from MoinMoin import wiki_lambda
from MoinMoin.wiki import AuthenticatedActor, Revision, Wiki, WriteIndeterminate
from MoinMoin.wiki_http import HttpResponse, WikiHttpApp
from MoinMoin.wiki_sessions import SQLiteSessionStore
from MoinMoin.wiki_sqlite import SQLiteStore


ORIGIN = "https://wiki.example"
MOUNT = "/wiki"
PAGE = "문서/첫 장"
CHILD = "Managers"
RAW_PAGE = "/pages/" + quote(PAGE, safe="/")
EDITORS = {"manager", "coauthor"}
MEMBERS = EDITORS | {"reader", "outsider"}
FORM_HEADERS = {"origin": ORIGIN, "content-type": "application/x-www-form-urlencoded"}


def can_edit(actor, *_):
    return actor is not None and actor.account_id in EDITORS


def can_read(actor, name):
    return actor is not None and (
        actor.account_id in EDITORS or actor.account_id == "reader" and name == PAGE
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


def verify_edits(store_a, sessions_a, store_b, sessions_b):
    def handler(wiki, sessions, *, allow_edits=True):
        return wiki_lambda.LambdaHttpApp(WikiHttpApp(
            wiki, authenticate, sessions, origin=ORIGIN, home_page=PAGE,
            script_root=MOUNT, allow_edits=allow_edits,
        ))

    first_wiki = Wiki.from_store(store_a, may_read=can_read)
    second_wiki = Wiki.from_store(store_b, may_read=can_read)
    first = handler(first_wiki, sessions_a)
    second = handler(second_wiki, sessions_b)
    disabled = handler(second_wiki, sessions_b, allow_edits=False)
    edit = "/edit/" + quote(PAGE, safe="/")
    editor_a = login(first, "manager")
    editor_b = login(second, "coauthor")
    reader = login(second, "reader")
    outsider = login(second, "outsider")
    original = store_b.read_revision(PAGE, None)
    assert original.number == 2

    def save(cookie, source, *, base=2, origin=ORIGIN):
        return event(
            "POST", edit, cookies=[cookie] if cookie else [], headers={**FORM_HEADERS, "origin": origin},
            body=urlencode({"revision": base, "text": source}),
        )

    invoke(disabled, event("GET", edit, cookies=[editor_a]), 404)
    assert "/edit/" not in invoke(disabled, event("GET", RAW_PAGE, cookies=[editor_a]), 200)["body"]
    assert 'href="' + MOUNT + edit + '"' in invoke(first, event("GET", RAW_PAGE, cookies=[editor_a]), 200)["body"]
    assert invoke(first, event("GET", edit), 303)["headers"]["location"] == MOUNT + "/login"
    assert invoke(first, save(None, "anonymous write"), 303)["headers"]["location"] == MOUNT + "/login"
    invoke(first, event("GET", edit, cookies=[outsider]), 403)
    missing = invoke(first, event("GET", "/edit/Missing", cookies=[editor_a]), 404)
    assert "Wiki source" not in missing["body"]
    invoke(first, save(outsider, "unreadable write"), 403)
    invoke(first, save(reader, "denied write"), 403)
    invoke(first, save(editor_a, "wrong origin", origin="https://other.example"), 403)
    invoke(first, save(editor_a, "invalid base", base=0), 400)
    invoke(first, save(editor_a, original.text.replace("\n", "\r\n")), 422)
    assert store_b.read_revision(PAGE, None) == original

    for app, cookie in ((first, editor_a), (second, editor_b)):
        form = invoke(app, event("GET", edit, cookies=[cookie]), 200)["body"]
        assert f'action="{MOUNT}{edit}"' in form and 'name="revision" value="2"' in form
        assert "&lt;&lt;Include(Managers)&gt;&gt;" in form

    barrier = Barrier(2, timeout=5)

    def submit(app, cookie, title):
        barrier.wait()
        response = app(save(cookie, f"= {title} =\r\nSecond line"), None)
        return title, response

    with ThreadPoolExecutor(max_workers=2) as workers:
        pending = (workers.submit(submit, first, editor_a, "First edit"),
                   workers.submit(submit, second, editor_b, "Second edit"))
        results = {result[1]["statusCode"]: result for result in (job.result() for job in pending)}
    assert set(results) == {303, 409}, results
    winner, committed = results[303]
    loser, conflict = results[409]
    assert committed["headers"]["location"] == MOUNT + RAW_PAGE
    assert "page changed" in conflict["body"] and "Open the latest revision" in conflict["body"]
    assert "<form" not in conflict["body"]
    current = invoke(second, event("GET", RAW_PAGE, cookies=[editor_b]), 200)["body"]
    assert winner in current and loser not in current
    history = invoke(first, event("GET", RAW_PAGE, query="rev=2", cookies=[reader]), 200)["body"]
    assert "Current wiki body" in history and winner not in history
    assert store_b.read_revision(PAGE, None) == Revision(3, f"= {winner} =\nSecond line")
    assert store_b.read_revision(PAGE, 2) == original

    attempts = []

    def uncertain(name, text, expected_revision, *, actor, comment):
        attempts.append(text)
        if text == "Committed despite uncertainty":
            store_a.commit_revision(name, text, expected_revision, actor=actor, comment=comment)
        raise WriteIndeterminate("internal-attempt")

    uncertain_app = handler(Wiki(store_a, may_read=can_read, update=uncertain), sessions_a)
    uncertain_sources = ("Uncommitted write", "Committed despite uncertainty")
    for text in uncertain_sources:
        result = invoke(uncertain_app, save(editor_a, text, base=3), 503)
        assert "save could not be confirmed" in result["body"] and "Open the latest revision" in result["body"]
        assert "<form" not in result["body"] and "internal-attempt" not in result["body"]
    visible = invoke(second, event("GET", RAW_PAGE, cookies=[editor_b]), 200)["body"]
    assert "Committed despite uncertainty" in visible and "Uncommitted write" not in visible
    assert store_b.read_revision(PAGE, None) == Revision(4, "Committed despite uncertainty")
    assert tuple(attempts) == uncertain_sources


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
        second = SQLiteStore(revisions, may_update=can_edit)
        first_sessions, second_sessions = SQLiteSessionStore(sessions), SQLiteSessionStore(sessions)
        verify(owner, first_sessions, second, second_sessions)
        verify_edits(owner, first_sessions, second, second_sessions)
    verify_binary()
    print("Installed Lambda v2 payload, binary response, shared SQLite sessions and conditional edits passed")
