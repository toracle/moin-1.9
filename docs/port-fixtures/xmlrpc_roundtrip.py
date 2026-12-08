# -*- coding: utf-8 -*-
"""Characterize real loopback XML-RPC2 against an explicitly disposable wiki."""
from __future__ import print_function

import os
import re
import shutil
import sys
from threading import Thread
from wsgiref.simple_server import make_server

try:
    from urllib.parse import urlencode
    from urllib.request import Request, urlopen
    from xmlrpc.client import Binary, Fault, ServerProxy
except ImportError:
    from urllib import urlencode
    from urllib2 import Request, urlopen
    from xmlrpclib import Binary, Fault, ServerProxy

from MoinMoin import wsgiapp, user
from MoinMoin.config.multiconfig import DefaultConfig
from werkzeug.test import create_environ

PAGE = u"한글문서"
GROUP = "FixtureGroup"
EDITOR = "FixtureEditor"
PASSWORD = "Local synthetic password only 124"
BLOB = b"\x00\xff\x80\r\n"
HEADER = u"#acl FixtureGroup:read,write All:\n"
FIRST = HEADER + u"첫 번째 리비전\n"
SECOND = HEADER + u"두 번째 리비전\n"
THIRD = HEADER + u"포팅본 리비전\n"


def run(mode, directory, installed=False):
    if mode == "seed":
        source = os.path.join(os.path.dirname(wsgiapp.__file__), "..", "wiki", "data")
        shutil.copytree(source, directory)

    class Config(DefaultConfig):
        data_dir = directory
        data_underlay_dir = None
        secrets = "Synthetic local wiki test configuration only"
        actions_excluded = []
        acl_rights_before = "FixtureEditor:read,write,admin"
        acl_rights_default = "All:read"
        xmlrpc_overwrite_user = True
        cookie_name = "portfixture"

    if installed and mode == "browser":
        Config.cache_dir = os.path.join(directory, "cache", "portfixture-cold")

    sys.modules["MoinMoin._tests.wikiconfig"] = sys.modules[__name__]
    if installed:
        import runpy
        import sysconfig
        from pathlib import Path
        from types import ModuleType

        assert Path(wsgiapp.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
        fixture_config = ModuleType("wikiconfig")
        fixture_config.__file__ = __file__
        fixture_config.Config = Config
        sys.modules["wikiconfig"] = fixture_config
        driver = Path(sysconfig.get_path("data")) / "share/moin/server/moin.wsgi"
        app = runpy.run_path(str(driver))["application"]
    else:
        app = wsgiapp.Application(Config)
    if mode == "seed":
        context = wsgiapp.init(app.Request(create_environ()))
        account = user.User(context, name=EDITOR, password=PASSWORD)
        account.email = "fixture@example.invalid"
        account.save()
        for name in ("FixtureMember", "FixtureOutsider"):
            account = user.User(context, name=name, password=PASSWORD)
            account.email = name.lower() + "@example.invalid"
            if name == "FixtureMember":
                account.jid = "fixture-member@example.invalid"
                account.language = "ko"
            account.save()

    server = make_server("127.0.0.1", 0, app)
    worker = Thread(target=server.serve_forever)
    worker.daemon = True
    worker.start()
    try:
        base_url = "http://127.0.0.1:%d" % server.server_port
        if mode == "browser":
            page_url = base_url + "/" + GROUP
            headers = {"Accept-Language": "ko"} if installed else {}
            response = urlopen(Request(page_url, headers=headers), timeout=5)
            try:
                assert response.getcode() == 200
                page = response.read()
                assert b"FixtureMember" in page
                if installed:
                    assert u"찾기".encode("utf-8") in page
            finally:
                response.close()
            if installed:
                from MoinMoin.config import url_prefix_static

                response = urlopen(base_url + url_prefix_static + "/common/moinmoin.png", timeout=5)
                try:
                    assert response.getcode() == 200
                    assert response.read(8) == b"\x89PNG\r\n\x1a\n"
                finally:
                    response.close()
                print("Installed WSGI static asset passed")
            print("HTTP browser page view passed")
            return
        rpc = ServerProxy(base_url + "/?action=xmlrpc2")
        token = rpc.getAuthToken(EDITOR, PASSWORD)
        assert token, "valid legacy credentials must authenticate"
        if mode == "editor":
            edit_url = base_url + "/" + GROUP + "?action=edit&editor=text"
            headers = {"Cookie": "MOIN_SESSION_portfixture=" + token}
            response = urlopen(Request(edit_url, headers=headers), timeout=5)
            try:
                form = response.read()
            finally:
                response.close()
            assert b'name="savetext"' in form
            fields = {}
            for field in ("rev", "ticket"):
                pattern = ('name="%s" value="([^"]+)"' % field).encode("ascii")
                fields[field] = re.search(pattern, form).group(1).decode("ascii")
            fields.update(action="edit", editor="text", button_save="Save",
                          savetext=" * FixtureMember\n\nBrowser edit marker\n")
            response = urlopen(Request(edit_url, data=urlencode(fields).encode("ascii"),
                                       headers=headers), timeout=5)
            try:
                response.read()
            finally:
                response.close()
            assert "Browser edit marker" in rpc.getPage(GROUP)
            print("HTTP browser editor save passed")
            return
        assert rpc.getAuthToken(EDITOR, "incorrect") == ""

        def as_user(auth_token, method, *args):
            return rpc.system.multicall([
                {"methodName": "applyAuthToken", "params": [auth_token]},
                {"methodName": method, "params": list(args)},
            ])
        def authenticated(method, *args):
            result = as_user(token, method, *args)
            assert result[0] == ["SUCCESS"], result[0]
            assert isinstance(result[1], list), result[1]
            return result[1][0]

        if mode == "seed":
            assert authenticated("putPage", GROUP, u" * FixtureMember\n")
            assert authenticated("putPage", PAGE, FIRST)
            assert authenticated("putPage", PAGE, SECOND)
            assert authenticated("putAttachment", PAGE, "opaque.bin", Binary(BLOB))
        try:
            rpc.getPage(PAGE)
        except Fault as error:
            assert (error.faultCode, error.faultString) == (
                1, "You are not allowed to read this page.")
        else:
            raise AssertionError("anonymous read unexpectedly succeeded")

        assert authenticated("getPageVersion", PAGE, 1) == FIRST
        assert authenticated("getPage", PAGE) == (THIRD if mode == "reopen" else SECOND)
        assert authenticated("getPageVersion", PAGE, 2) == SECOND
        assert authenticated("getAttachment", PAGE, "opaque.bin").data == BLOB
        member = rpc.getAuthToken("FixtureMember", PASSWORD)
        outsider = rpc.getAuthToken("FixtureOutsider", PASSWORD)
        assert member and outsider
        expected = THIRD if mode == "reopen" else SECOND
        assert as_user(member, "getPage", PAGE) == [["SUCCESS"], [expected]]
        assert as_user(outsider, "getPage", PAGE) == [
            ["SUCCESS"], {"faultCode": 1, "faultString": "You are not allowed to read this page."}]
        assert as_user(outsider, "putPage", PAGE, THIRD) == [
            ["SUCCESS"], {"faultCode": 1, "faultString": "You are not allowed to edit this page"}]
        if mode == "write":
            assert authenticated("putPage", PAGE, THIRD)
            assert authenticated("getPage", PAGE) == THIRD
        print("HTTP XML-RPC2 %s passed" % mode)
    finally:
        server.shutdown()
        server.server_close()
        worker.join()


if __name__ == "__main__":
    mode, directory = sys.argv[1:3]
    flags = sys.argv[3:]
    if mode not in ("seed", "read", "write", "reopen", "browser", "editor") or not os.path.isabs(directory):
        raise SystemExit("expected seed|read|write|reopen|browser|editor and an absolute disposable data directory")
    if flags and (flags != ["installed"] or mode in ("seed", "reopen")):
        raise SystemExit("installed is only valid for the port modes")
    run(mode, directory, installed=bool(flags))
