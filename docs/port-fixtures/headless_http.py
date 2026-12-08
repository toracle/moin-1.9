"""Read protected SQLite wiki pages over the installed HTTP application."""

from contextlib import closing
from http.client import HTTPConnection
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import quote, urlencode
from wsgiref.simple_server import WSGIRequestHandler, make_server

from MoinMoin.wiki import AuthenticatedActor, ReadDenied, Wiki
from MoinMoin.wiki_attachments import AttachmentReader, FilesystemAttachmentStore, MAX_ATTACHMENT_BYTES
from MoinMoin.wiki_http import WikiHttpApp
from MoinMoin.wiki_sessions import SQLiteSessionStore
from MoinMoin.wiki_sqlite import SQLiteStore
from MoinMoin.wikiutil import quoteWikinameFS


MOUNT = "/private"
PAGE = "Area/첫 페이지"
BODY = "Visible wiki body"
INCLUDE = "Restricted section"
ATTACHMENT = "그림 1.bin"
BLOB = b"\x00\xff\x19 test file"
MANAGER = AuthenticatedActor("manager-id", "fixture")
READER = AuthenticatedActor("reader-id", "fixture")
OUTSIDER = AuthenticatedActor("outsider-id", "fixture")
ACCOUNTS = {"manager": MANAGER, "reader": READER, "outsider": OUTSIDER}


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def verify(directory):
    revisions = directory / "wiki.sqlite3"
    sessions = directory / "sessions.sqlite3"
    store = SQLiteStore(revisions, may_update=lambda actor, *_: actor == MANAGER)
    store.initialize()
    store.create_page(PAGE, f"Previous wiki body\n<<Include({INCLUDE})>>")
    store.commit_revision(PAGE, f"{BODY}\n<<Include({INCLUDE})>>", 1, actor=MANAGER, comment="")
    store.create_page(INCLUDE, f"Restricted wiki body [[attachment:{ATTACHMENT}|Download]]")
    pages = directory / "data" / "pages"
    files = pages / quoteWikinameFS(INCLUDE) / "attachments"
    files.mkdir(parents=True)
    (files / ATTACHMENT).write_bytes(BLOB)
    with (files / "large.bin").open("wb") as large:
        large.truncate(MAX_ATTACHMENT_BYTES + 1)
    outside = directory / "external.bin"
    outside.write_bytes(BLOB)
    (files / "external.bin").symlink_to(outside)
    other = pages / quoteWikinameFS("Other page") / "attachments"
    other.mkdir(parents=True)
    (other / "internal.bin").write_bytes(BLOB)
    (files / "internal.bin").symlink_to(other / "internal.bin")
    files_store = FilesystemAttachmentStore(pages)
    access = []

    class ObservedAttachments:
        def read(self, page, name, max_bytes):
            access.append((page, name))
            return files_store.read(page, name, max_bytes)

    attachment_store = ObservedAttachments()
    SQLiteSessionStore(sessions).initialize()
    now = 1000

    def may_read(actor, name):
        return actor == MANAGER or (actor == READER and name != INCLUDE)

    def authenticate(account, password):
        return ACCOUNTS.get(account) if password == "fixture password" else None

    with make_server("127.0.0.1", 0, None, handler_class=QuietHandler) as server:
        origin = f"http://127.0.0.1:{server.server_port}"

        def install_app(*, allow_edits=False, attachments=None):
            wiki = Wiki.from_store(SQLiteStore(revisions, may_update=lambda actor, *_: actor == MANAGER),
                                   may_read=may_read)
            app = WikiHttpApp(wiki, authenticate, SQLiteSessionStore(sessions), origin=origin,
                              home_page=PAGE, script_root=MOUNT, session_lifetime=5, clock=lambda: now,
                              allow_edits=allow_edits, attachment_store=attachments)

            def mounted(environ, start_response):
                assert environ["PATH_INFO"].startswith(MOUNT + "/")
                environ["SCRIPT_NAME"] = MOUNT
                environ["PATH_INFO"] = environ["PATH_INFO"][len(MOUNT):]
                return app(environ, start_response)

            server.set_app(mounted)
            return app.page_url(PAGE)

        def request(path, expected, *, method="GET", headers=None, body=None, binary=False):
            with closing(HTTPConnection("127.0.0.1", server.server_port, timeout=5)) as connection:
                connection.request(method, path, body=body, headers=headers or {})
                result = connection.getresponse()
                data = result.read()
                if not binary:
                    data = data.decode("utf-8")
                assert result.status == expected, (path, result.status, data)
                assert result.getheader("Cache-Control") == "private, no-store"
                assert result.getheader("X-Content-Type-Options") == "nosniff"
                return data, dict(result.getheaders())

        def login(account, password="fixture password", expected=303):
            return request(MOUNT + "/login", expected, method="POST", headers={
                "Origin": origin, "Content-Type": "application/x-www-form-urlencoded",
            }, body=urlencode({"account": account, "password": password}))

        page = install_app()
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            data, headers = request(page, 303)
            assert BODY not in data and headers["Location"] == MOUNT + "/login"
            assert f'action="{MOUNT}/login"' in request(headers["Location"], 200)[0]
            data, headers = login("manager", "wrong", 401)
            assert "Sign-in failed." in data and "Set-Cookie" not in headers
            request(MOUNT + "/login", 403, method="POST")
            _, logged_in = login("manager")
            assert logged_in["Location"] == page
            cookie = logged_in["Set-Cookie"]
            assert all(option in cookie for option in ("HttpOnly", "SameSite=Lax", "Max-Age=5", f"Path={MOUNT}"))
            manager = {"Cookie": cookie.split(";", 1)[0]}
            reader = {"Cookie": login("reader")[1]["Set-Cookie"].split(";", 1)[0]}
            outsider = {"Cookie": login("outsider")[1]["Set-Cookie"].split(";", 1)[0]}
            assert install_app() == page
            assert "Restricted wiki body" in request(page, 200, headers=manager)[0]
            limited = request(page, 200, headers=reader)[0]
            assert BODY in limited and "Restricted" not in limited
            assert "Previous wiki body" in request(page + "?rev=1", 200, headers=reader)[0]
            assert BODY not in request(page, 403, headers=outsider)[0]
            request(page + "?rev=99", 404, headers=reader)
            request(page + "?rev=1&rev=2", 400, headers=reader)
            request(page, 303, headers={"Cookie": "moin_session=invalid"})

            attachment = MOUNT + "/attachments/" + quote(INCLUDE)
            download = attachment + "?" + urlencode({"name": ATTACHMENT})
            request(download, 404, headers=manager)
            install_app(attachments=attachment_store)
            assert f'href="{download}">Download</a>' in request(page, 200, headers=manager)[0]
            assert download not in request(page, 200, headers=reader)[0]
            assert access == []
            assert request(download, 303)[1]["Location"] == MOUNT + "/login"
            request(download, 403, headers=reader)
            assert access == []
            data, headers = request(download, 200, headers=manager, binary=True)
            assert data == BLOB and access == [(INCLUDE, ATTACHMENT)]
            assert headers["Content-Type"] == "application/octet-stream"
            assert headers["Content-Disposition"] == "attachment; filename*=UTF-8''" + quote(ATTACHMENT)
            request(attachment + "?name=unknown.bin", 404, headers=manager)
            request(attachment + "?name=large.bin", 413, headers=manager)
            request(attachment + "?name=external.bin", 404, headers=manager)
            request(attachment + "?name=internal.bin", 404, headers=manager)
            request(MOUNT + "/attachments/Missing?name=other.bin", 404, headers=manager)
            assert access[-1] == (INCLUDE, "internal.bin")
            reader_service = AttachmentReader(Wiki.from_store(store, may_read=may_read), attachment_store)
            assert reader_service.read(INCLUDE, ATTACHMENT, actor=MANAGER) == BLOB
            try:
                reader_service.read(INCLUDE, ATTACHMENT, actor=READER)
            except ReadDenied:
                pass
            else:
                raise AssertionError("attachment is readable by a denied actor")
            assert access.count((INCLUDE, ATTACHMENT)) == 2
            assert install_app(allow_edits=True) == page
            edit = page.replace(MOUNT + "/pages/", MOUNT + "/edit/", 1)
            form, _ = request(edit, 200, headers=manager)
            assert f'action="{edit}"' in form and 'name="revision" value="2"' in form
            form_headers = {"Origin": origin, "Content-Type": "application/x-www-form-urlencoded"}
            update = urlencode({"revision": 2, "text": BODY + "\r\nNew line"})
            request(edit, 403, method="POST", headers={**reader, **form_headers}, body=update)
            _, saved = request(edit, 303, method="POST", headers={**manager, **form_headers}, body=update)
            assert saved["Location"] == page
            assert "New line" in request(page, 200, headers=reader)[0]
            assert "New line" not in request(page + "?rev=2", 200, headers=reader)[0]
            request(MOUNT + "/logout", 405, headers=manager)
            request(MOUNT + "/logout", 403, method="POST", headers=manager)
            assert BODY in request(page, 200, headers=manager)[0]
            _, headers = request(MOUNT + "/logout", 303, method="POST", headers={**manager, "Origin": origin})
            assert "Max-Age=0" in headers["Set-Cookie"]
            request(page, 303, headers=manager)
            now += 5
            request(page, 303, headers=reader)
            tls_origin = "https://wiki.example"
            tls_app = WikiHttpApp(Wiki.from_store(store, may_read=may_read), authenticate,
                                 SQLiteSessionStore(sessions), origin=tls_origin, home_page=PAGE)
            response = tls_app.handle("POST", "/login", headers={
                "origin": tls_origin, "content-type": "application/x-www-form-urlencoded",
            }, body=urlencode({"account": "manager", "password": "fixture password"}).encode("ascii"))
            tls_cookie = dict(response.headers)["Set-Cookie"]
            assert response.status == 303 and tls_cookie.startswith("__Secure-moin_session=")
            assert "; Secure" in tls_cookie and "; HttpOnly" in tls_cookie
            active = {"Cookie": login("manager")[1]["Set-Cookie"].split(";", 1)[0]}
            revisions.rename(directory / "unavailable-wiki.sqlite3")
            assert BODY not in request(page, 503, headers=active)[0]
            sessions.rename(directory / "unavailable-sessions.sqlite3")
            assert BODY not in request(page, 503, headers=active)[0]
        finally:
            server.shutdown()
            thread.join(timeout=5)


if __name__ == "__main__":
    with TemporaryDirectory() as temporary:
        verify(Path(temporary))
    print("Installed wiki HTTP login, protected reads and edits, attachments, expiry, and revocation passed")
