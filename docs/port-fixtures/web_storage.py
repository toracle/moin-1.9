"""Verify installed WSGI applications share a reader within each farm wiki."""

from contextlib import contextmanager
from pathlib import Path
from shutil import copytree
import sys
from tempfile import TemporaryDirectory
from threading import Thread
from types import ModuleType
from wsgiref.simple_server import make_server

from MoinMoin import wsgiapp

sys.path.insert(0, str(Path(__file__).resolve().parent))
from http_acceptance import EDITOR, FIRST, PAGE, PASSWORD, HTTPWiki, application  # noqa: E402
sys.path.pop(0)


class FarmHTTPWiki(HTTPWiki):
    def __init__(self, server, host):
        super().__init__(server)
        self.host = host

    def request(self, path, verb="GET", body=None, headers=None):
        headers = dict(headers or {}, Host=self.host)
        return super().request(path, verb, body, headers)


@contextmanager
def serving(app):
    with make_server("127.0.0.1", 0, app) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def configure_farm(directory):
    farm = sys.modules["farmconfig"] = ModuleType("farmconfig")
    farm.__file__ = __file__
    farm.wikis = [(name, r"https?://" + name + r"\.invalid(?:/|$)") for name in ("alpha", "beta")]

    class EqualConfigs:
        __hash__ = None

        def __eq__(self, other):
            return isinstance(other, EqualConfigs)

    for name in ("alpha", "beta"):
        source = directory / name
        application(str(source), "installed", "normal")

        class EqualConfig(EqualConfigs, sys.modules["wikiconfig"].Config):
            pass

        module = sys.modules[name] = ModuleType(name)
        module.__file__ = __file__
        module.Config = EqualConfig


def main(seed):
    assert (seed / ".moin-http-fixture").is_file()
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        for name in ("alpha", "beta"):
            copytree(seed, directory / name)
        configure_farm(directory)

        from MoinMoin.wiki_filesystem import FilesystemPageService

        class ObservedService(FilesystemPageService):
            def __init__(self, cfg):
                super().__init__(cfg)
                self.config = cfg
                self.reads = []

            def read_revision(self, request, page_name, number):
                assert request.cfg is self.config
                self.reads.append((request.action, page_name, number, request.user.name))
                return super().read_revision(request, page_name, number)

        services = []

        def build(cfg):
            service = ObservedService(cfg)
            services.append(service)
            return service

        app = wsgiapp.Application(page_service_factory=build)
        with serving(app) as server:
            for site in ("alpha", "beta"):
                wiki = FarmHTTPWiki(server, site + ".invalid")
                wiki.editor = wiki.wire("getAuthToken", EDITOR, PASSWORD)
                assert wiki.as_user("putPage", "FixtureFarmPage", site + " content\n") is True
                wiki.page("/FixtureFarmPage?action=raw&rev=0", body=(site + " content\r\n").encode())
                assert wiki.wire("getPage", "FixtureFarmPage") == site + " content\n"
                assert wiki.as_user("getPageVersion", PAGE, 1) == FIRST
                assert wiki.wire("getPageVersion", PAGE, 1) == {
                    "faultCode": 1, "faultString": "You are not allowed to read this page.",
                }
        assert len(services) == 2
        for site, service in zip(("alpha", "beta"), services):
            assert service.config.siteid == site
            assert service.reads == [
                ("raw", "FixtureFarmPage", 0, ""),
                ("xmlrpc2", "FixtureFarmPage", None, ""),
                ("xmlrpc2", PAGE, 1, EDITOR),
                ("xmlrpc2", PAGE, 1, ""),
            ], service.reads

        with serving(wsgiapp.Application(page_service_factory=build)) as server:
            wiki = FarmHTTPWiki(server, "alpha.invalid")
            wiki.page("/FixtureFarmPage?action=raw", body=b"alpha content\r\n")
        assert len(services) == 3 and services[0].config is services[2].config
    print("Installed raw and XML-RPC readers share each wiki service and isolate farms, applications, and actors")


if __name__ == "__main__":
    main(Path(sys.argv[1]))
