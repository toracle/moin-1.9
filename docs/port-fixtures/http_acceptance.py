# -*- coding: utf-8 -*-
"""Run the same loopback HTTP assertions on pristine and installed Moin."""
from __future__ import print_function

import hashlib
from io import BytesIO
import json
import os
import re
import runpy
import sys
import tarfile
import zipfile
import zlib
from threading import Thread
from types import ModuleType
from wsgiref.simple_server import make_server

try:
    from email import message_from_bytes as parse_email
    from http.client import HTTPConnection
    from http.cookies import SimpleCookie
    from shlex import quote as shell_quote
    from urllib.parse import quote, urlencode
    from xmlrpc import client as rpc_wire
except ImportError:
    from email import message_from_string as parse_email
    from httplib import HTTPConnection
    from Cookie import SimpleCookie
    from pipes import quote as shell_quote
    from urllib import quote, urlencode
    import xmlrpclib as rpc_wire

from MoinMoin import action, config, wsgiapp, wikiutil, xmlrpc
from MoinMoin.config.multiconfig import DefaultConfig, getConfig
from MoinMoin.security import Permissions

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from xmlrpc_roundtrip import BLOB, EDITOR, FIRST, GROUP, PAGE, PASSWORD, SECOND
sys.path.pop(0)

PUBLIC = "FixturePublic"
PUBLIC_TEXT = u"Fixture acceptance marker. See [[FixtureGroup]].\n"
EDIT_RACE = "FixtureEditRace"
EDIT_RACE_ACL = u"#acl FixtureMember:read,write All:read\n"
EDIT_RACE_FIRST = EDIT_RACE_ACL + u"Original fixture text.\n"
EDIT_RACE_CURRENT = EDIT_RACE_ACL + u"Committed XML-RPC text.\n"
EDIT_RACE_DRAFT = EDIT_RACE_ACL + u"Unsaved browser draft.\n"
COOKIE = "MOIN_SESSION_portfixture="
REVISION_EPOCH = 1000000000
REVISION_PAGE = u"합성리비전"
REVISION_FIRST = u"공개였던 첫 번째 원문\n"
REVISION_CURRENT = u"#acl FixtureEditor:read,write All:\n현재 제한된 두 번째 원문\n"
UNDERLAY_TEXT = u"기본 레이어 본문\n"
SHADOW_TEXT = u"로컬 레이어 본문\n"
DELETED_TEXT = u"삭제 전 원문\n"
POLICY_TEXT = u"Request policy test source\n"
FRAGMENT_TEXT = u"Earlier fragment\n<<Include(FixtureFragmentPublic)>>\n<<Include(FixtureFragmentPrivate)>>\n"
FRAGMENT_PUBLIC = u"Public included body"
FRAGMENT_PRIVATE = u"Private included body"


class RequestPolicy(Permissions):
    def read(self, pagename):
        if pagename == "FixturePolicyControlled" and self.request.environ.get("REQUEST_METHOD"):
            return False
        return self.__getattr__("read")(pagename)


def application(directory, deployment, profile):
    assert os.path.isfile(os.path.join(directory, ".moin-http-fixture")), directory

    class Config(DefaultConfig):
        data_dir = directory
        data_underlay_dir = None
        page_front_page = PUBLIC
        interwikiname = "FixtureWiki"
        secrets = dict.fromkeys(("action/cache", "wikiutil/tickets", "xmlrpc/ProcessMail",
                                 "xmlrpc/RemoteScript", "jabberbot"),
                                "Synthetic local wiki test configuration only")
        acl_rights_before = "FixtureEditor:read,write,delete,revert,admin"
        acl_rights_default = "All:read"
        superuser = [EDITOR]
        actions_excluded = [name for name in DefaultConfig.actions_excluded if name != "xmlrpc"]
        xmlrpc_overwrite_user = True
        cookie_name = "portfixture"
        url_prefix_action = "action"
        surge_action_limits = None
        backup_users = [EDITOR]
        backup_include = [os.path.join(directory, "backup-fixture")]
        backup_compression = "gz"
        backup_exclude = staticmethod(lambda path: False)

    if profile == "disabled-rpc":
        Config.actions_excluded = DefaultConfig.actions_excluded
    elif profile == "raw-revisions":
        Config.data_underlay_dir = os.path.join(directory, "underlay")
        Config.SecurityPolicy = RequestPolicy
    elif profile == "reopen":
        # Derived request caches have their own compatibility boundary.
        # Reopen the wiki's persisted pages, attachments, users and sync tags.
        Config.cache_dir = os.path.join(directory, "cache", "legacy-reopen")
    elif profile == "headless-edit-reopen":
        Config.cache_dir = os.path.join(directory, "cache", deployment + "-headless-reopen")
    elif profile == "local-mail":
        Config.sitename = u"Synthetic 위키"
        Config.mail_from = u"fixture-wiki@example.invalid"
        Config.mail_sendmail = "cat > " + shell_quote(os.path.join(directory, "captured-mail"))

    module = ModuleType("wikiconfig")
    module.Config = Config
    module.__file__ = __file__
    sys.modules["wikiconfig"] = module

    if deployment == "installed":
        import sysconfig
        from pathlib import Path

        assert sys.version_info[:2] == (3, 15), sys.version
        assert sys.flags.isolated
        assert Path(wsgiapp.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
        wiki = os.path.join(sysconfig.get_path("data"), "share", "moin")
    else:
        assert sys.version_info[:3] == (2, 7, 18), sys.version
        wiki = os.path.join(os.path.dirname(wsgiapp.__file__), "..", "wiki")
    driver = os.path.join(wiki, "server", "moin.wsgi")
    return runpy.run_path(driver)["application"]


class HTTPWiki(object):
    def __init__(self, server):
        self.port = server.server_port
        self.origin = "http://127.0.0.1:%d" % self.port
        self.editor = None

    def request(self, path, verb="GET", body=None, headers=None):
        conn = HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request(verb, path, body=body, headers=headers or {})
            response = conn.getresponse()
            return response.status, dict((name.lower(), value)
                                         for name, value in response.getheaders()), response.read()
        finally:
            conn.close()

    def page(self, path, markers=(), absent=(), status=200, cookie=None, form=None, headers=None,
             content_type=None, body=None, verb="GET", disposition=None):
        request_headers = dict(headers or {})
        if cookie:
            request_headers["Cookie"] = COOKIE + cookie
        if form is not None:
            verb = "POST"
            request_headers["Content-Type"] = "application/x-www-form-urlencoded"
        result, response_headers, content = self.request(
            path, verb, None if form is None else urlencode(form), request_headers)
        assert result == status, "%s returned %s (expected %s)" % (path, result, status)
        if body is not None:
            assert content == body, "%s returned unexpected bytes" % path
        for marker in markers:
            assert marker.encode("utf-8") in content, "%s omitted %r" % (path, marker)
        for marker in absent:
            assert marker.encode("utf-8") not in content, "%s unexpectedly showed %r" % (path, marker)
        if content_type is not None:
            assert response_headers.get("content-type", "").split(";")[0] == content_type, response_headers
        if disposition is not None:
            equal(response_headers.get("content-disposition"), disposition)
        evidence = {"status": result, "content_type": response_headers.get("content-type", "").lower()}
        if "location" in response_headers:
            evidence["location"] = response_headers["location"].replace(self.origin, "")
        if "vary" in response_headers:
            evidence["vary"] = sorted(value.strip().lower() for value in response_headers["vary"].split(","))
        return evidence, content

    def wire(self, method, *args, **options):
        version = options.pop("version", 2)
        assert not options, options
        path = "/?action=xmlrpc2" if version == 2 else "/?action=xmlrpc"
        request = rpc_wire.dumps(args, methodname=method, allow_none=True)
        if not isinstance(request, bytes):
            request = request.encode("utf-8")
        status, headers, response = self.request(path, "POST", request, {"Content-Type": "text/xml"})
        assert status == 200 and headers.get("content-type", "").startswith("text/xml"), (
            method, status, headers.get("content-type"))
        try:
            return rpc_wire.loads(response)[0][0]
        except rpc_wire.Fault as error:
            # Application faults are values. An internal traceback fails the case.
            assert "File " not in error.faultString, "%s: %s" % (
                method, error.faultString.splitlines()[0])
            return {"faultCode": error.faultCode, "faultString": error.faultString}

    def as_user(self, method, *args, **options):
        token = options.pop("token", self.editor)
        assert not options and token, options
        result = self.wire("system.multicall", [
            {"methodName": "applyAuthToken", "params": [token]},
            {"methodName": method, "params": list(args)},
        ])
        assert result[0] == ["SUCCESS"], result
        return result[1][0] if isinstance(result[1], list) else result[1]


def page_files(directory):
    pages = os.path.join(directory, "pages")
    result = {}
    for root, _, filenames in os.walk(pages):
        for filename in filenames:
            path = os.path.join(root, filename)
            relative = os.path.relpath(path, pages)
            if filename == "current" or set(relative.split(os.sep)) & {"revisions", "attachments"}:
                with open(path, "rb") as source:
                    result[relative] = hashlib.sha256(source.read()).hexdigest()
    return result


def equal(received, expected):
    assert received == expected, (received, expected)
    return received


def scenarios(wiki, directory, profile):
    cases = {}

    def case(name, function, *args, **kwargs):
        try:
            cases[name] = {"value": function(*args, **kwargs)}
        except Exception as error:
            cases[name] = {"error": "%s: %s" % (type(error).__name__, error)}

    def page(name, path, **kwargs):
        case(name, lambda: wiki.page(path, **kwargs)[0])

    if profile == "disabled-rpc":
        disabled = {"faultCode": 1, "faultString": "This moin wiki does not allow xmlrpc method calls."}
        case("config.xmlrpc2_disabled", lambda: equal(wiki.wire("getRPCVersionSupported"), disabled))
        case("config.xmlrpc1_disabled", lambda: equal(wiki.wire("getRPCVersionSupported", version=1), disabled))
        return cases

    if profile == "raw-revisions":
        revision_scenarios(wiki, directory, case)
        return cases

    if profile in ("headless-edit-intervene", "headless-edit-reopen"):
        wiki.editor = wiki.wire("getAuthToken", EDITOR, PASSWORD)
        assert wiki.editor and not isinstance(wiki.editor, dict), wiki.editor
        acl = u"#acl FixtureGroup:read,write All:\n"
        if profile == "headless-edit-intervene":
            equal(wiki.as_user("putPage", PAGE, acl + "The existing XML-RPC writer updated this page.\n"), True)
        else:
            marker = "Headless edit from the installed Python library."
            page("headless.edit.browser", "/" + quote(PAGE.encode("utf-8")),
                 cookie=wiki.editor, markers=(marker,))
            case("headless.edit.rpc.current", lambda: equal(wiki.as_user("getPage", PAGE), acl + marker + "\n"))
            case("headless.edit.rpc.previous", lambda: equal(wiki.as_user("getPageVersion", PAGE, 2), SECOND))
        return cases

    if profile == "reopen":
        wiki.editor = wiki.wire("getAuthToken", EDITOR, PASSWORD)
        assert wiki.editor and not isinstance(wiki.editor, dict), wiki.editor
        case("migration.browser_edit", lambda: equal(wiki.wire("getPage", PUBLIC), "Fixture browser edit marker.\n"))
        case("migration.browser_upload", lambda: equal(wiki.wire("getAttachment", PUBLIC, "browser.bin").data, BLOB)
             == BLOB)
        case("migration.reverted_page", lambda: equal(wiki.wire("getPage", "FixtureRenamed"), "Revision one.\n"))
        case("migration.deleted_page", lambda: equal(wiki.wire("getPage", "FixtureBrowserNew"),
             {"faultCode": 1, "faultString": "No such page was found."}))
        case("migration.merged_page", lambda: equal(wiki.as_user("getPage", "FixtureSync"), SECOND))
        page("migration.sync_tag", "/FixtureSync?action=showtags", markers=("RemoteFixture",))
        case("migration.original_revision", lambda: equal(wiki.as_user("getPageVersion", PAGE, 1), FIRST))
        case("migration.edit_race", edit_race_history, wiki, directory)
        return cases

    if profile == "seed-sync":
        wiki.editor = wiki.wire("getAuthToken", EDITOR, PASSWORD)
        diff = wiki.as_user("getDiff", PAGE, None, 2)
        equal(wiki.as_user("mergeDiff", "FixtureLegacySync", diff["diff"], 2, None, None,
                           "LegacyFixture", "FixtureLegacySync"), 1)
        return cases

    prefix = "/" + PUBLIC
    private = "/" + quote(PAGE.encode("utf-8"))
    wiki.editor = wiki.wire("getAuthToken", EDITOR, PASSWORD)
    assert wiki.editor and not isinstance(wiki.editor, dict), wiki.editor
    equal(wiki.as_user("putPage", PUBLIC, PUBLIC_TEXT), True)

    if profile == "local-mail":
        case("action.subscribe.local_mail", subscriptions, wiki, prefix)
        case("action.recoverpass.local_mail", recover_account, wiki, directory, prefix)
        return cases

    equal(wiki.as_user("putPage", "Fixture With Space", u"Canonical marker.\n"), True)
    before = page_files(directory)

    page("route.front_page", "/", markers=("Fixture acceptance marker",))
    page("route.page", prefix, markers=("Fixture acceptance marker",))
    raw_text = PUBLIC_TEXT.replace("\n", "\r\n").encode("utf-8")
    page("route.action_prefix", "/action/raw/" + PUBLIC + "?action=raw", body=raw_text)
    page("route.canonical_redirect", "/Fixture_With_Space", status=302)
    page("route.missing_page", "/FixtureMissing", status=404)
    page("route.head", prefix, verb="HEAD", body=b"")
    page("route.static", config.url_prefix_static + "/common/moinmoin.png", content_type="image/png")
    page("route.favicon", "/favicon.ico")
    page("route.robots", "/robots.txt", content_type="text/plain")
    page("route.unknown_action", prefix + "?action=FixtureUnknown", markers=("Unknown action",))
    page("route.utf8_acl_allow", private, cookie=wiki.editor, markers=(u"두 번째 리비전",))
    page("route.utf8_acl_deny", private, status=403, absent=(u"두 번째 리비전",))

    bodies = {
        "raw": {"body": raw_text},
        "show": {"markers": ("Fixture acceptance marker",)},
        "recall": {"markers": ("Fixture acceptance marker",)},
        "print": {"markers": ("Fixture acceptance marker",)},
        "content": {"markers": ("Fixture acceptance marker",)},
        "format": {"markers": ("Fixture acceptance marker",)},
        "refresh": {"markers": ("Fixture acceptance marker",)},
        "info": {"markers": ("Revision History",)},
        "login": {"markers": ('name="password"',)},
        "userprefs": {"markers": ("You must login",)},
        "titleindex": {"markers": (PUBLIC,)},
        "links": {"markers": (PUBLIC, GROUP)},
        "sitemap": {"markers": (PUBLIC,), "content_type": "text/xml"},
        "rss_rc": {"markers": (PUBLIC,)},
        "LikePages": {"markers": ("LikePages",)},
        "LocalSiteMap": {"markers": (GROUP,)},
        "fullsearch": {"status": 302},
    }
    params = {
        "recall": "&rev=1",
        "format": "&mimetype=text/plain",
        "fullsearch": "&value=FixturePublic&titlesearch=1",
    }
    for name, expectations in sorted(bodies.items()):
        page("action." + name, prefix + "?action=" + name + params.get(name, ""), **expectations)
    page("action.goto", prefix + "?action=goto&target=" + GROUP, status=302)
    page("action.recall.private_revision", private + "?action=recall&rev=1", cookie=wiki.editor,
         markers=(u"첫 번째 리비전",), absent=(u"두 번째 리비전",))
    page("action.diff", private + "?action=diff&rev1=1&rev2=2", cookie=wiki.editor,
         markers=("Differences between revisions 1 and 2", u"첫", u"두"))
    page("action.AttachFile.list", private + "?action=AttachFile", cookie=wiki.editor, markers=("opaque.bin",))
    page("action.AttachFile.download", private + "?action=AttachFile&do=get&target=opaque.bin",
         cookie=wiki.editor, body=BLOB)
    page("action.Save", prefix + "?action=Save", body=raw_text,
         disposition='attachment; filename="FixturePublic.txt"')
    page("action.sisterpages", prefix + "?action=sisterpages", markers=("/FixturePublic FixturePublic",))
    page("action.supplementation", prefix, form={"action": "supplementation"}, cookie=wiki.editor, status=302)
    page("action.newpage", prefix, form={"action": "newpage", "pagename": "FixtureNew"}, cookie=wiki.editor,
         status=302)
    page("action.recoverpass.mail_disabled", prefix + "?action=recoverpass", markers=("not enabled for mail",))
    page("action.subscribe.mail_disabled", prefix + "?action=subscribe", cookie=wiki.editor,
         markers=("not enabled for mail/Jabber",))
    page("action.unsubscribe.no_subscription", prefix + "?action=unsubscribe", cookie=wiki.editor,
         markers=("You need to be subscribed",))
    page("action.SubscribeUser.form", prefix + "?action=SubscribeUser", cookie=wiki.editor,
         markers=('name="users"',))
    page("action.backup.disabled", prefix + "?action=backup", markers=("not allowed to do remote backup",))
    page("action.newaccount.superuser_gate", prefix + "?action=newaccount", markers=("not allowed to do",))
    page("action.MyPages.default_excluded", prefix + "?action=MyPages", markers=("Unknown action",))
    page("action.CopyPage.default_excluded", prefix + "?action=CopyPage", markers=("Unknown action",))
    case("storage.read_preserves_content", lambda: equal(page_files(directory), before) == before)

    case("rpc.getRPCVersionSupported", lambda: equal(wiki.wire("getRPCVersionSupported"), 2))
    case("rpc.legacy_version", lambda: equal(wiki.wire("getRPCVersionSupported", version=1), 1))
    case("rpc.getMoinVersion", wiki.wire, "getMoinVersion")
    case("rpc.getPage", lambda: equal(wiki.as_user("getPage", PAGE), SECOND))
    case("rpc.getPageVersion", lambda: equal(wiki.as_user("getPageVersion", PAGE, 1), FIRST))
    case("rpc.getPage.missing", lambda: equal(wiki.wire("getPage", "FixtureMissing"),
         {"faultCode": 1, "faultString": "No such page was found."}))
    case("rpc.getPage.acl", lambda: equal(wiki.wire("getPage", PAGE),
         {"faultCode": 1, "faultString": "You are not allowed to read this page."}))
    case("rpc.getAllPages", lambda: sorted(wiki.wire("getAllPages")))
    case("rpc.getAllPagesEx", lambda: sorted(wiki.as_user("getAllPagesEx", {"include_revno": True})))
    case("rpc.getPageInfo", lambda: page_info(wiki.as_user("getPageInfo", PAGE)))
    case("rpc.getPageInfoVersion", lambda: page_info(wiki.as_user("getPageInfoVersion", PAGE, 1)))
    case("rpc.getProcessingInstruction", lambda: equal(wiki.wire("getProcessingInstruction", PUBLIC,
         "language"), "en"))
    case("rpc.getProcessingInstructionVersion", lambda: equal(wiki.wire("getProcessingInstructionVersion",
         PUBLIC, 1, "language"), "en"))
    case("rpc.getRecentChanges", lambda: [page_info(row, keep_date=False) for row in
         wiki.as_user("getRecentChanges", rpc_wire.DateTime("20000101T00:00:00"))])
    case("rpc.getPageHTML", lambda: check_html(wiki.as_user("getPageHTML", PAGE), u"두 번째 리비전"))
    case("rpc.getPageHTMLVersion", lambda: check_html(wiki.as_user("getPageHTMLVersion", PAGE, 1),
         u"첫 번째 리비전"))
    case("rpc.listLinks", lambda: equal(wiki.wire("listLinks", PUBLIC), [{"name": GROUP, "type": 0}]))
    case("rpc.searchPages", lambda: search(wiki.wire("searchPages", PUBLIC)))
    case("rpc.searchPagesEx", lambda: search(wiki.wire("searchPagesEx", PUBLIC, "title", 100, False, 0, False),
         wiki.origin))
    case("rpc.getUserProfile", lambda: equal(wiki.as_user("getUserProfile").get("name"), EDITOR))
    case("rpc.getUserLanguageByJID", lambda: equal(wiki.wire("getUserLanguageByJID",
         "fixture-missing@example.invalid"), "en"))
    case("rpc.getUserLanguageByJID.registered", lambda: equal(wiki.wire("getUserLanguageByJID",
         "fixture-member@example.invalid"), "ko"))
    case("rpc.getJabberAuthToken", jabber_auth, wiki)
    case("rpc.getBotTranslations", lambda: bot_translations(wiki))
    case("rpc.getAuthToken", lambda: equal(wiki.wire("getAuthToken", EDITOR, "Invalid Fixture password"), ""))
    case("rpc.applyAuthToken", lambda: equal(wiki.wire("applyAuthToken", wiki.editor), "SUCCESS"))
    case("rpc.deleteAuthToken", lambda: delete_token(wiki))
    case("rpc.listAttachments", lambda: equal(wiki.as_user("listAttachments", PAGE), ["opaque.bin"]))
    case("rpc.getAttachment", lambda: equal(wiki.as_user("getAttachment", PAGE, "opaque.bin").data, BLOB) ==
         BLOB)
    case("rpc.interwikiName", interwiki_name, wiki, directory)

    case("rpc.plugin.HelloWorld", lambda: equal(wiki.wire("HelloWorld", "Fixture"), "Hello World!\nFixture"))
    case("rpc.plugin.WhoAmI", lambda: equal(wiki.as_user("WhoAmI"), "You are FixtureEditor. valid=1."))
    case("rpc.plugin.UpdateGroup", lambda: update_group(wiki))
    case("rpc.plugin.putClientInfo", lambda: client_info(wiki, directory))
    case("rpc.plugin.FixtureEcho", lambda: equal(wiki.wire("FixtureEcho", "fixture"), "fixture"))
    page("action.FixtureAction", prefix + "?action=FixtureAction", markers=("Fixture action marker",))
    case("rpc.unknown_method", lambda: equal(wiki.wire("FixtureUnknown"),
         {"faultCode": 1, "faultString": "No such method: FixtureUnknown."}))

    case("action.login.logout", browser_login_logout, wiki, prefix, private)
    case("action.userprefs.authenticated", lambda: wiki.page(prefix + "?action=userprefs", cookie=wiki.editor,
         markers=("Settings", 'sub=prefs'))[0])
    page("action.userprefs.preferences_form", prefix + "?action=userprefs&sub=prefs", cookie=wiki.editor,
         markers=('name="language"', 'name="email"'))
    case("action.newaccount.create", create_account, wiki, prefix)
    case("action.bookmark", lambda: bookmark(wiki, prefix))
    case("action.quicklink.quickunlink", lambda: quicklinks(wiki, prefix))
    case("action.edit.save", edit_page, wiki, prefix)
    case("action.edit.stale_draft_after_rpc_put", edit_race, wiki, directory)
    case("action.RenamePage", browser_rename, wiki)
    case("action.revert", browser_revert, wiki)
    case("action.DeletePage", browser_delete, wiki)
    case("action.AttachFile.upload", browser_attachment, wiki, prefix)
    case("action.Load", upload_page, wiki, prefix)
    case("action.PackagePages", download_package, wiki, prefix)
    case("action.backup.archive", download_backup, wiki, directory, prefix)
    case("rpc.putPage", lambda: equal(wiki.as_user("putPage", "FixtureMutate", u"Revision one.\n"), True))
    case("rpc.renamePage", lambda: rename_page(wiki))
    case("rpc.revertPage", lambda: revert_page(wiki))
    case("rpc.putAttachment", lambda: upload_attachment(wiki))
    case("rpc.deleteAttachment", lambda: delete_attachment(wiki))
    case("rpc.getDiff", lambda: diff_result(wiki.as_user("getDiff", PAGE, 1, 2)))
    case("rpc.getDiff.current", lambda: equal(wiki.as_user("getDiff", PAGE, 2, None),
         {"faultCode": "ALREADY_CURRENT", "faultString": "There are no changes."}))
    case("rpc.mergeDiff", merge_diff, wiki)
    page("action.showtags", "/FixtureSync?action=showtags", markers=("RemoteFixture",))
    page("migration.read_legacy_sync_tag", "/FixtureLegacySync?action=showtags", markers=("LegacyFixture",))
    case("storage.write_manifest", page_files, directory)
    return cases


def page_info(row, keep_date=True):
    row = dict(row)
    assert isinstance(row.get("lastModified"), rpc_wire.DateTime), row
    date = row.pop("lastModified")
    if keep_date:
        row["lastModified"] = date.value
    return row


def write_revision_fixture(directory):
    """Lay out synthetic revisions using the persisted current-pointer format."""
    underlay = os.path.join(directory, "underlay")
    entries = (
        (directory, REVISION_PAGE, 2, {1: REVISION_FIRST, 2: REVISION_CURRENT}),
        (underlay, "FixtureUnderlayOnly", 1, {1: UNDERLAY_TEXT}),
        (underlay, "FixtureShadowed", 1, {1: UNDERLAY_TEXT}),
        (directory, "FixtureShadowed", 2, {2: SHADOW_TEXT}),
        (directory, "FixtureDeletedOnly", 2, {1: DELETED_TEXT}),
        (directory, "FixturePolicyControlled", 1, {1: POLICY_TEXT}),
        (directory, "FixtureFragment", 2, {1: FRAGMENT_TEXT, 2: u"Later fragment\n"}),
        (directory, "FixtureFragmentPublic", 1, {1: FRAGMENT_PUBLIC + "\n"}),
        (directory, "FixtureFragmentPrivate", 1, {1: u"#acl FixtureEditor:read All:\n" + FRAGMENT_PRIVATE + "\n"}),
        (underlay, "FixtureDeletedShadow", 1, {1: UNDERLAY_TEXT}),
        (directory, "FixtureDeletedShadow", 2, {1: DELETED_TEXT}),
    )
    for layer, name, current, revisions in entries:
        page_dir = os.path.join(layer, "pages", wikiutil.quoteWikinameFS(name))
        revisions_dir = os.path.join(page_dir, "revisions")
        os.makedirs(revisions_dir)
        with open(os.path.join(page_dir, "current"), "wb") as target:
            target.write(("%08d\n" % current).encode("ascii"))
        for rev, body in sorted(revisions.items()):
            path = os.path.join(revisions_dir, "%08d" % rev)
            with open(path, "wb") as target:
                target.write(body.replace("\n", "\r\n").encode("utf-8"))
            timestamp = REVISION_EPOCH + rev
            os.utime(path, (timestamp, timestamp))


def revision_scenarios(wiki, directory, case):
    wiki.editor = wiki.wire("getAuthToken", EDITOR, PASSWORD)
    assert wiki.editor and not isinstance(wiki.editor, dict), wiki.editor
    denied = {"faultCode": 1, "faultString": "You are not allowed to read this page."}
    missing = {"faultCode": 1, "faultString": "No such page was found."}
    underlay = os.path.join(directory, "underlay")
    before = (page_files(directory), page_files(underlay))

    def raw(name, requested, body, status=200, cookie=None, mimetype="text/plain"):
        path = "/" + quote(name.encode("utf-8")) + "?action=raw"
        if requested is not None:
            path += "&rev=%d" % requested
        if mimetype != "text/plain":
            path += "&mimetype=" + quote(mimetype)
        headers = {"Cookie": COOKIE + cookie} if cookie else None
        received_status, response_headers, received = wiki.request(path, headers=headers)
        expected = body.replace("\n", "\r\n").encode("utf-8")
        equal(received_status, status)
        equal(received, expected)
        content_type = response_headers.get("content-type", "").lower()
        equal(content_type.split(";")[0], mimetype)
        last_modified = response_headers.get("last-modified")
        # Page assigns last_modified on its context, but neither runtime sends
        # the header through the shipped WSGI entry point.
        equal(last_modified, None)
        return [status, content_type, last_modified, hashlib.sha256(received).hexdigest()]

    def legacy_rpc():
        result = wiki.wire("getPageVersion", "FixtureUnderlayOnly", 1, version=1)
        assert isinstance(result, rpc_wire.Binary), result
        return equal(result.data.decode("utf-8"), UNDERLAY_TEXT)

    def rpc(name, requested, expected):
        return equal(wiki.wire("getPageVersion", name, requested), expected)

    def fragment_rpc(editor=False):
        get = wiki.as_user if editor else wiki.wire
        html = check_html(get("getPageHTMLVersion", "FixtureFragment", 1), FRAGMENT_PUBLIC)
        assert "Earlier fragment" in html and "Later fragment" not in html, html
        assert (FRAGMENT_PRIVATE in html) == editor, html
        return html

    for name, requested, expected in (
        ("FixtureUnderlayOnly", None, UNDERLAY_TEXT),
        ("FixtureShadowed", None, SHADOW_TEXT),
        ("FixtureShadowed", 1, missing),
        ("FixtureDeletedOnly", None, missing),
        ("FixtureDeletedOnly", 1, DELETED_TEXT),
        ("FixtureDeletedOnly", 2, missing),
        ("FixtureDeletedShadow", None, UNDERLAY_TEXT),
        ("FixtureDeletedShadow", 1, UNDERLAY_TEXT),
        ("FixtureMissing", None, missing),
    ):
        label = name + "." + ("current" if requested is None else str(requested))
        exists = expected != missing
        raw_text = expected if exists else "Page %s not found." % name
        case("raw." + label, raw, name, requested, raw_text, status=200 if exists else 404)
        case("rpc2." + label, rpc, name, requested, expected)

    case("raw.unicode_current", raw, REVISION_PAGE, None, REVISION_CURRENT, cookie=wiki.editor)
    case("raw.unicode_history", raw, REVISION_PAGE, 1, REVISION_FIRST, cookie=wiki.editor,
         mimetype="text/x-wiki")
    case("raw.zero_selects_current", raw, "FixtureShadowed", 0, SHADOW_TEXT)
    case("raw.negative_revision_missing", raw, "FixtureShadowed", -1,
         "Page FixtureShadowed not found.", status=404)
    case("raw.malformed_revision_selects_current", lambda: wiki.page(
        "/FixtureShadowed?action=raw&rev=not-a-number", content_type="text/plain",
        body=SHADOW_TEXT.replace("\n", "\r\n").encode("utf-8"))[0])
    case("rpc2.unicode_current", lambda: equal(
        wiki.as_user("getPageVersion", REVISION_PAGE, None), REVISION_CURRENT))
    case("rpc2.unicode_history", lambda: equal(wiki.as_user("getPageVersion", REVISION_PAGE, 1), REVISION_FIRST))
    case("rpc2.zero_selects_current", rpc, "FixtureShadowed", 0, SHADOW_TEXT)
    case("rpc2.negative_revision_missing", rpc, "FixtureShadowed", -1, missing)
    case("rpc2.numeric_revision_uses_integer_filename", rpc, "FixtureUnderlayOnly", 1.5, UNDERLAY_TEXT)
    case("raw.current_acl_applies_to_history", lambda: wiki.page(
        "/" + quote(REVISION_PAGE.encode("utf-8")) + "?action=raw&rev=1", status=403,
        content_type="text/html", absent=(REVISION_FIRST.strip(),))[0])
    case("rpc2.current_acl_applies_to_history", lambda: equal(wiki.wire("getPageVersion", REVISION_PAGE, 1), denied))
    case("raw.request_policy", lambda: wiki.page(
        "/FixturePolicyControlled?action=raw", status=403, content_type="text/html",
        absent=(POLICY_TEXT.strip(),))[0])
    case("rpc2.request_policy", rpc, "FixturePolicyControlled", 1, denied)
    case("html.rpc.historical_public", fragment_rpc)
    case("html.rpc.historical_editor", fragment_rpc, True)
    case("html.browser.historical_public", lambda: wiki.page(
        "/FixtureFragment?action=recall&rev=1", markers=("Earlier fragment", FRAGMENT_PUBLIC),
        absent=(FRAGMENT_PRIVATE, "Later fragment"))[0])
    case("html.browser.historical_editor", lambda: wiki.page(
        "/FixtureFragment?action=recall&rev=1", cookie=wiki.editor,
        markers=("Earlier fragment", FRAGMENT_PUBLIC, FRAGMENT_PRIVATE), absent=("Later fragment",))[0])
    case("rpc1.binary_revision", legacy_rpc)
    case("storage.raw_reads_preserve_content", lambda: equal(
        (page_files(directory), page_files(underlay)), before) == before)


def check_html(html, marker):
    assert marker in html and "<p" in html, html
    return html


def search(rows, origin=None):
    assert rows and rows[0][0] == PUBLIC, rows
    if origin:
        return [[name, context, url.replace(origin, "")] for name, context, url in rows]
    return rows


def delete_token(wiki):
    token = wiki.wire("getAuthToken", "FixtureMember", PASSWORD)
    equal(wiki.wire("applyAuthToken", token), "SUCCESS")
    equal(wiki.wire("deleteAuthToken", token), "SUCCESS")
    return equal(wiki.wire("applyAuthToken", token), {"faultCode": "INVALID", "faultString": "Invalid token."})


def jabber_auth(wiki):
    secret = getConfig(wiki.origin + "/").secrets["jabberbot"]
    token = wiki.wire("getJabberAuthToken", "fixture-member@example.invalid", secret)
    assert token and not isinstance(token, dict), token
    equal(wiki.as_user("getPage", PAGE, token=token), SECOND)
    return equal(wiki.wire("deleteAuthToken", token), "SUCCESS")


def bot_translations(wiki):
    catalogs = wiki.wire("getBotTranslations")
    assert catalogs and "faultCode" not in catalogs, catalogs
    return catalogs


def update_group(wiki):
    equal(wiki.as_user("UpdateGroup", "FixtureExtraGroup", "Fixture group comment", ["FixtureMember"]), True)
    text = wiki.wire("getPage", "FixtureExtraGroup")
    assert " * FixtureMember" in text, text
    return text


def interwiki_name(wiki, directory):
    name, identifier = wiki.wire("interwikiName")
    assert re.match(r"^[0-9a-f]{32}-[0-9]+$", identifier), identifier
    equal(wiki.wire("interwikiName"), [name, identifier])
    with open(os.path.join(directory, "meta")) as source:
        assert identifier in source.read()
    return equal(name, "FixtureWiki")


def client_info(wiki, directory):
    equal(wiki.wire("putClientInfo", "FixtureClient", "example.invalid"), 0)
    with open(os.path.join(directory, "xmlrpc-log")) as source:
        fields = source.read().strip().split()
    assert fields[0].isdigit(), fields
    return equal(fields[1:], ["FixtureClient", "example.invalid"])


def edit_page(wiki, path):
    url = path + "?action=edit&editor=text"
    _, body = wiki.page(url, cookie=wiki.editor, markers=('name="savetext"',))
    fields = {"rev": form_field(body, "rev"), "ticket": ticket(body)}
    text = "Fixture browser edit marker.\n"
    fields.update(action="edit", editor="text", button_save="Save", savetext=text)
    result, _ = wiki.page(url, cookie=wiki.editor, form=fields, markers=("Fixture browser edit marker",))
    equal(wiki.wire("getPage", PUBLIC), text)
    return result


def edit_race(wiki, directory):
    created = equal(wiki.as_user("putPage", EDIT_RACE, EDIT_RACE_FIRST), True)
    equal(wiki.wire("getPageInfo", EDIT_RACE)["version"], 1)
    member = wiki.wire("getAuthToken", "FixtureMember", PASSWORD)
    assert member and not isinstance(member, dict), member
    url = "/" + EDIT_RACE + "?action=edit&editor=text"
    initial, body = wiki.page(url, cookie=member, markers=("Original fixture text.",))
    revision = equal(form_field(body, "rev"), "1")
    original_ticket = ticket(body)

    updated = equal(wiki.as_user("putPage", EDIT_RACE, EDIT_RACE_CURRENT), True)
    persisted = edit_race_history(wiki, directory)
    stale, conflict = wiki.page(
        url, cookie=member, markers=("Edit conflict - other version:", "Edit conflict - your version:",
                                    "Committed XML-RPC text.", "Unsaved browser draft."),
        form={"action": "edit", "editor": "text", "button_save": "Save",
              "savetext": EDIT_RACE_DRAFT, "rev": revision, "ticket": original_ticket})
    equal(form_field(conflict, "rev"), "2")

    reopened, body = wiki.page(url, cookie=member, markers=('name="button_load_draft"',))
    draft_revision = equal(form_field(body, "draft_rev"), revision)
    draft_timestamp = form_field(body, "draft_ts")
    assert draft_timestamp.isdigit() and int(draft_timestamp) > 0
    loaded, _ = wiki.page(
        url, cookie=member, markers=("Unsaved browser draft.", "Committed XML-RPC text."),
        form={"action": "edit", "editor": "text", "button_load_draft": "Load Draft",
              "draft_ts": draft_timestamp, "draft_rev": draft_revision, "ticket": ticket(body)})
    equal(edit_race_history(wiki, directory), persisted)
    return {"rpc": [created, updated], "browser": [initial, stale, reopened, loaded],
            "history": persisted}


def edit_race_history(wiki, directory):
    equal(wiki.wire("getPage", EDIT_RACE), EDIT_RACE_CURRENT)
    equal(wiki.wire("getPageVersion", EDIT_RACE, 1), EDIT_RACE_FIRST)
    equal(wiki.wire("getPageInfo", EDIT_RACE)["version"], 2)
    page_directory = os.path.join(directory, "pages", EDIT_RACE)
    with open(os.path.join(page_directory, "current"), "rb") as pointer:
        equal(pointer.read(), b"00000002\n")
    revision_directory = os.path.join(page_directory, "revisions")
    equal(sorted(os.listdir(revision_directory)), ["00000001", "00000002"])
    for revision, text in enumerate((EDIT_RACE_FIRST, EDIT_RACE_CURRENT), 1):
        with open(os.path.join(revision_directory, "%08d" % revision), "rb") as source:
            equal(source.read(), text.replace("\n", "\r\n").encode("utf-8"))

    local, global_log = (os.path.join(root, "edit-log") for root in (page_directory, directory))
    edits = []
    for path in (local, global_log):
        with open(path, "rb") as log:
            entries = [line.split("\t") for line in log.read().decode("utf-8").splitlines()]
        entries = [fields for fields in entries if fields[3] == EDIT_RACE]
        equal([fields[1:4] for fields in entries],
              [["00000001", "SAVENEW", EDIT_RACE], ["00000002", "SAVE", EDIT_RACE]])
        for fields in entries:
            assert fields[0].isdigit() and int(fields[0]) > 0, fields
            assert fields[6], fields
            equal(fields[7:], ["", ""])
        equal(entries[0][6], entries[1][6])
        edits.append(entries)
    equal(*edits)
    return [fields[1:] for fields in edits[0]]


def browser_login_logout(wiki, path, private):
    form = urlencode({"action": "login", "login": "Login", "name": EDITOR, "password": PASSWORD})
    status, headers, _ = wiki.request(path, "POST", form, {"Content-Type": "application/x-www-form-urlencoded"})
    equal(status, 200)
    cookie = SimpleCookie(headers.get("set-cookie", ""))
    token = cookie[COOKIE.rstrip("=")].value
    allowed, _ = wiki.page(private, cookie=token, markers=(u"두 번째 리비전",))
    logged_out, _ = wiki.page(path, cookie=token, form={"action": "logout", "logout": "Logout"},
                              markers=("You are now logged out",))
    denied, _ = wiki.page(private, cookie=token, status=403, absent=(u"두 번째 리비전",))
    return [allowed, logged_out, denied]


def create_account(wiki, path):
    _, form = wiki.page(path + "?action=newaccount", cookie=wiki.editor, markers=('name="password1"',))
    result, _ = wiki.page(path, cookie=wiki.editor, markers=("User account created",), form={
        "action": "newaccount", "ticket": ticket(form), "create": "Create Profile",
        "name": "FixtureNewUser", "password1": PASSWORD, "password2": PASSWORD,
        "email": "fixture-new-user@example.invalid",
    })
    token = wiki.wire("getAuthToken", "FixtureNewUser", PASSWORD)
    assert token and not isinstance(token, dict), token
    equal(wiki.as_user("getUserProfile", token=token)["name"], "FixtureNewUser")
    return result


def subscriptions(wiki, path):
    subscribed, _ = wiki.page(path + "?action=subscribe", cookie=wiki.editor, markers=("have been subscribed",))
    assert any(PUBLIC in page for page in wiki.as_user("getUserProfile")["subscribed_pages"])
    unsubscribed, _ = wiki.page(path + "?action=unsubscribe", cookie=wiki.editor,
                                markers=("subscription to this page has been removed",))
    equal(wiki.as_user("getUserProfile").get("subscribed_pages", []), [])
    return [subscribed, unsubscribed]


def recover_account(wiki, directory, path):
    wiki.page(path + "?action=recoverpass", markers=('name="account_sendmail"',))
    requested, _ = wiki.page(path, markers=("If this account exists an email was sent",), form={
        "action": "recoverpass", "account_sendmail": "Send", "name": "FixtureOutsider",
    })
    with open(os.path.join(directory, "captured-mail"), "rb") as source:
        data = source.read()
    mail = parse_email(data)
    equal(mail["BCC"], "fixtureoutsider@example.invalid")
    equal(mail["Auto-Submitted"], "auto-generated")
    from email.header import decode_header
    subject = u"".join(part.decode(encoding or "ascii") if isinstance(part, bytes) else part
                        for part, encoding in decode_header(mail["Subject"]))
    equal(subject, u"[Synthetic 위키] Your wiki account data")
    contents = mail.get_payload(decode=True).decode("utf-8")
    match = re.search(r"Password recovery token: ([0-9]+-[0-9a-f]{40})", contents)
    assert match, "recovery email lacks a usable token"
    password = "Second synthetic password 427"
    changed, _ = wiki.page(path, markers=("Your password has been changed",), form={
        "action": "recoverpass", "token": match.group(1), "name": "FixtureOutsider",
        "password": password, "password_repeat": password,
    })
    equal(wiki.wire("getAuthToken", "FixtureOutsider", PASSWORD), "")
    token = wiki.wire("getAuthToken", "FixtureOutsider", password)
    assert token and not isinstance(token, dict), token
    return [requested, changed]


def bookmark(wiki, path):
    wiki.page(path + "?action=bookmark&time=1700000000000000", cookie=wiki.editor)
    profile = wiki.as_user("getUserProfile")
    equal(profile["bookmarks"]["FixtureWiki"], "1700000000000000")
    wiki.page(path + "?action=bookmark&time=del", cookie=wiki.editor)
    return equal(wiki.as_user("getUserProfile").get("bookmarks", {}), {})


def quicklinks(wiki, path):
    wiki.page(path + "?action=quicklink", cookie=wiki.editor, markers=("quicklink to this page has been added",))
    assert any(PUBLIC in link for link in wiki.as_user("getUserProfile")["quicklinks"])
    wiki.page(path + "?action=quickunlink", cookie=wiki.editor, markers=("quicklink to this page has been removed",))
    return equal(wiki.as_user("getUserProfile").get("quicklinks"), [])


def ticket(body):
    return form_field(body, "ticket")


def form_field(body, field):
    match = re.search(('name="%s" value="([^"]+)"' % field).encode("ascii"), body)
    assert match, "missing %s in action form" % field
    return match.group(1).decode("ascii")


def browser_rename(wiki):
    equal(wiki.as_user("putPage", "FixtureBrowserOld", "Browser lifecycle first.\n"), True)
    _, form = wiki.page("/FixtureBrowserOld?action=RenamePage", cookie=wiki.editor,
                        markers=('name="newpagename"',))
    result, _ = wiki.page("/FixtureBrowserOld", cookie=wiki.editor, status=301, form={
        "action": "RenamePage", "ticket": ticket(form), "rename": "Rename", "newpagename": "FixtureBrowserNew",
    })
    assert "Browser lifecycle first." in wiki.wire("getPage", "FixtureBrowserNew")
    return result


def browser_revert(wiki):
    equal(wiki.as_user("putPage", "FixtureBrowserNew", "Browser lifecycle change.\n"), True)
    _, form = wiki.page("/FixtureBrowserNew?action=revert&rev=1", cookie=wiki.editor,
                        markers=("Really revert this page?",))
    result, _ = wiki.page("/FixtureBrowserNew", cookie=wiki.editor, form={
        "action": "revert", "ticket": ticket(form), "revert": "Revert", "rev": "1",
    })
    equal(wiki.wire("getPage", "FixtureBrowserNew"), "Browser lifecycle first.\n")
    return result


def browser_delete(wiki):
    _, form = wiki.page("/FixtureBrowserNew?action=DeletePage", cookie=wiki.editor,
                        markers=("Really delete this page?",))
    result, _ = wiki.page("/FixtureBrowserNew", cookie=wiki.editor, status=404, form={
        "action": "DeletePage", "ticket": ticket(form), "delete": "Delete",
    })
    equal(wiki.wire("getPage", "FixtureBrowserNew"), {"faultCode": 1, "faultString": "No such page was found."})
    return result


def browser_attachment(wiki, path):
    _, form = wiki.page(path + "?action=AttachFile", cookie=wiki.editor, markers=('name="file"',))
    status, _, response = post_file(wiki, path, "browser.bin", BLOB, {
        "action": "AttachFile", "do": "upload", "ticket": ticket(form),
    })
    assert status == 200 and b"bytes saved" in response, status
    return wiki.page(path + "?action=AttachFile&do=get&target=browser.bin", cookie=wiki.editor, body=BLOB,
                     disposition='inline; filename="browser.bin"')[0]


def post_file(wiki, path, filename, data, fields):
    boundary = "FixtureMimeBoundary"
    parts = []
    for name, value in sorted(fields.items()):
        parts.append(('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' %
                      (boundary, name, value)).encode("ascii"))
    parts.append(('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\n'
                  'Content-Type: application/octet-stream\r\n\r\n' % (boundary, filename)).encode("ascii"))
    parts.extend([data, ('\r\n--%s--\r\n' % boundary).encode("ascii")])
    return wiki.request(path, "POST", b"".join(parts), {
        "Content-Type": "multipart/form-data; boundary=" + boundary, "Cookie": COOKIE + wiki.editor,
    })


def upload_page(wiki, path):
    name = "FixtureLoaded"
    text = u"Loaded synthetic 한국어 page.\n"
    _, form = wiki.page(path + "?action=Load", cookie=wiki.editor, markers=('name="file"',))
    status, headers, _ = post_file(wiki, path, "upload.txt", text.encode("utf-8"), {
        "action": "Load", "Load": "Load", "rename": name, "ticket": ticket(form),
    })
    equal(status, 302)
    equal(wiki.wire("getPage", name), text)
    return equal(headers["location"].replace(wiki.origin, ""), "/" + name)


def download_package(wiki, path):
    wiki.page(path + "?action=PackagePages", cookie=wiki.editor, markers=('name="packagename"',))
    evidence, body = wiki.page(path, cookie=wiki.editor, content_type="application/zip",
                               disposition='inline; filename="fixture.zip"', form={
        "action": "PackagePages", "submit": "Package", "pagelist": PUBLIC,
        "packagename": "fixture.zip", "include_attachments": "1",
    })
    with zipfile.ZipFile(BytesIO(body)) as archive:
        equal(archive.read("1"), b"Fixture browser edit marker.\n")
        equal(archive.read("2_attachment"), BLOB)
        assert b"AddAttachment|2_attachment|browser.bin|FixturePublic|" in archive.read("MOIN_PACKAGE")
    return evidence


def download_backup(wiki, directory, path):
    folder = os.path.join(directory, "backup-fixture")
    os.mkdir(folder)
    with open(os.path.join(folder, "fixture.bin"), "wb") as output:
        output.write(BLOB)
    wiki.page(path + "?action=backup", cookie=wiki.editor, markers=("Downloading a backup",))
    evidence, body = wiki.page(path, cookie=wiki.editor, content_type="application/octet-stream",
                               form={"action": "backup", "do": "backup"})
    with tarfile.open(fileobj=BytesIO(body), mode="r:gz") as archive:
        members = archive.getmembers()
        assert len(members) == 1 and members[0].name.endswith("/backup-fixture/fixture.bin"), members
        equal(archive.extractfile(members[0]).read(), BLOB)
    return evidence


def rename_page(wiki):
    equal(wiki.as_user("renamePage", "FixtureMutate", "FixtureRenamed"), True)
    equal(wiki.wire("getPage", "FixtureRenamed"), "## page was renamed from FixtureMutate\nRevision one.\n")
    return wiki.wire("getPage", "FixtureMutate")


def revert_page(wiki):
    equal(wiki.as_user("putPage", "FixtureRenamed", "Revision two.\n"), True)
    equal(wiki.as_user("revertPage", "FixtureRenamed", "1"), True)
    return equal(wiki.wire("getPage", "FixtureRenamed"), "Revision one.\n")


def upload_attachment(wiki):
    equal(wiki.as_user("putAttachment", PUBLIC, "upload.bin", rpc_wire.Binary(BLOB)), True)
    return equal(wiki.wire("getAttachment", PUBLIC, "upload.bin").data, BLOB) == BLOB


def delete_attachment(wiki):
    equal(wiki.as_user("deleteAttachment", PUBLIC, "upload.bin"), True)
    return equal("upload.bin" in wiki.wire("listAttachments", PUBLIC), False)


def diff_result(result):
    assert isinstance(result.get("diff"), rpc_wire.Binary), result
    assert result["current"] == 2 and result["diffversion"] == 1 and not result["conflict"], result
    return hashlib.sha256(zlib.decompress(result["diff"].data)).hexdigest()


def merge_diff(wiki):
    source = wiki.as_user("getDiff", PAGE, None, 2)
    diff_result(source)
    result = wiki.as_user("mergeDiff", "FixtureSync", source["diff"], 2, None, None,
                          "RemoteFixture", "FixtureSync")
    equal(result, 1)
    return equal(wiki.as_user("getPage", "FixtureSync"), SECOND)


def write_plugins(directory):
    plugins = {
        "action/FixtureAction": ('def execute(pagename, request):\n'
                                 '    request.write("Fixture action marker")\n'),
        "xmlrpc/FixtureEcho": 'def execute(rpc, text):\n    return rpc._outstr(text)\n',
    }
    for name, code in plugins.items():
        with open(os.path.join(directory, "plugin", name + ".py"), "w") as output:
            output.write(code)


def inventory(cfg):
    return {
        "action_core": sorted(action.names),
        "action_plugins": sorted(wikiutil.getPlugins("action", cfg)),
        "action_registered": sorted(action.get_names(cfg)),
        "configured_exclusions": sorted(cfg.actions_excluded),
        "superuser_actions": sorted(cfg.actions_superuser),
        "rpc_methods": sorted(name[7:] for name in dir(xmlrpc.XmlRpc2) if name.startswith("xmlrpc_")),
        "rpc_plugins": sorted(wikiutil.getPlugins("xmlrpc", cfg)),
    }


def main(deployment, directory, profile):
    assert deployment in ("legacy", "installed") and profile in (
        "normal", "raw-revisions", "disabled-rpc", "local-mail", "seed-sync", "reopen",
        "headless-edit-intervene", "headless-edit-reopen")
    assert profile not in ("seed-sync", "reopen") or deployment == "legacy"
    app = application(directory, deployment, profile)
    if profile == "raw-revisions":
        write_revision_fixture(directory)
    write_plugins(directory)
    server = make_server("127.0.0.1", 0, app)
    thread = Thread(target=server.serve_forever)
    thread.daemon = True
    thread.start()
    try:
        wiki = HTTPWiki(server)
        discovered = inventory(getConfig(wiki.origin + "/"))
        results = scenarios(wiki, directory, profile)
        print(json.dumps({"inventory": discovered, "cases": results}, indent=2, sort_keys=True))
    finally:
        server.shutdown()
        server.server_close()
        thread.join()


if __name__ == "__main__":
    main(*sys.argv[1:])
