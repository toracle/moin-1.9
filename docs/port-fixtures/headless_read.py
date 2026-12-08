"""Exercise the installed Python API against a disposable Python 2.7 wiki."""

from hashlib import sha256
from pathlib import Path
import sys
import sysconfig

from MoinMoin import wiki, wikiutil
from MoinMoin.config.multiconfig import DefaultConfig


def raises(expected, operation, *args, **kwargs):
    try:
        operation(*args, **kwargs)
    except expected:
        return
    raise AssertionError(f"expected {expected.__name__}")


def persisted_files(directory):
    return {
        path.relative_to(directory): sha256(path.read_bytes()).hexdigest()
        for path in directory.rglob("*")
        if path.is_file() and "cache" not in path.relative_to(directory).parts
    }


def write_revisions(directory, page_name, current, revisions):
    page_dir = directory / "pages" / wikiutil.quoteWikinameFS(page_name)
    (page_dir / "revisions").mkdir(parents=True, exist_ok=True)
    (page_dir / "current").write_bytes(f"{current:08d}\n".encode("ascii"))
    for number, text in revisions.items():
        (page_dir / "revisions" / f"{number:08d}").write_bytes(text.replace("\n", "\r\n").encode())


def headless_reads(directory):
    underlay = directory / "underlay"

    class Config(DefaultConfig):
        data_dir = str(directory)
        data_underlay_dir = str(underlay)
        secrets = "Headless synthetic fixture only"
        acl_rights_before = "FixtureEditor:read,write,admin"
        acl_rights_default = "All:read"
        cache_dir = str(directory / "cache" / "headless-read")

    write_revisions(directory, "현재권한", 2, {
        1: "공개 원문\n",
        2: "#acl FixtureEditor:read All:\n현재 보호됨\n",
    })
    write_revisions(underlay, "HeadlessShadow", 1, {1: "underlay original\n"})
    write_revisions(directory, "HeadlessShadow", 2, {2: "local current\n"})
    write_revisions(underlay, "HeadlessFallback", 1, {1: "underlay current\n"})
    write_revisions(directory, "HeadlessFallback", 2, {1: "deleted local\n"})
    write_revisions(directory, "HeadlessTombstone", 2, {1: "deleted original\n"})
    engine = wiki.Wiki.from_filesystem(Config(__name__))

    account_ids = {}
    for profile in (directory / "user").iterdir():
        if profile.is_file():
            for line in profile.read_text(encoding="utf-8").splitlines():
                if line.startswith("name="):
                    account_ids[line.removeprefix("name=")] = profile.name
    member = wiki.AuthenticatedActor(account_ids["FixtureMember"], "given")
    editor = wiki.AuthenticatedActor(account_ids["FixtureEditor"], "given")
    outsider = wiki.AuthenticatedActor(account_ids["FixtureOutsider"], "given")
    before = persisted_files(directory)

    acl = "#acl FixtureGroup:read,write All:\n"
    assert engine.read_revision("한글문서", actor=member) == wiki.Revision(2, acl + "두 번째 리비전\n")
    assert engine.read_revision("한글문서", 1, actor=member) == wiki.Revision(1, acl + "첫 번째 리비전\n")
    raises(wiki.ReadDenied, engine.read_revision, "한글문서", actor=outsider)
    raises(wiki.ReadDenied, engine.read_revision, "현재권한", 1, actor=None)
    assert engine.read_revision("현재권한", 1, actor=editor) == wiki.Revision(1, "공개 원문\n")
    raises(wiki.RevisionNotFound, engine.read_revision, "AbsentPage", actor=None)
    raises(wiki.RevisionNotFound, engine.read_revision, "한글문서", 300, actor=member)
    raises(TypeError, engine.read_revision, "현재권한", actor="FixtureEditor")
    raises(wiki.ReadDenied, engine.read_revision, "현재권한", actor=wiki.AuthenticatedActor("0.0", "given"))
    assert engine.read_revision("HeadlessShadow", actor=None) == wiki.Revision(2, "local current\n")
    raises(wiki.RevisionNotFound, engine.read_revision, "HeadlessShadow", 1, actor=None)
    assert engine.read_revision("HeadlessFallback", 1, actor=None) == wiki.Revision(1, "underlay current\n")
    raises(wiki.RevisionNotFound, engine.read_revision, "HeadlessTombstone", actor=None)
    assert engine.read_revision("HeadlessTombstone", 1, actor=None) == wiki.Revision(1, "deleted original\n")
    assert persisted_files(directory) == before, "headless reads changed persisted wiki files"


def injected_store():
    class Store:
        def read_revision(self, name, number):
            assert name == "PublicPage", "unauthorized page lookup reached the store"
            return wiki.Revision(1, "contents") if number is None else None

    engine = wiki.Wiki(Store(), may_read=lambda actor, name: actor == "reader")
    assert engine.read_revision("PublicPage", actor="reader") == wiki.Revision(1, "contents")
    raises(wiki.ReadDenied, engine.read_revision, "PrivatePage", actor=None)
    raises(wiki.RevisionNotFound, engine.read_revision, "PublicPage", 2, actor="reader")
    raises(ValueError, engine.read_revision, "PublicPage", 0, actor="reader")


if __name__ == "__main__":
    directory = Path(sys.argv[1]).resolve()
    assert (directory / ".moin-http-fixture").is_file(), "expected a disposable legacy seed"
    assert Path(wiki.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    headless_reads(directory)
    injected_store()
    assert "MoinMoin.wsgiapp" not in sys.modules
    assert "MoinMoin.web.contexts" not in sys.modules
    print("Headless installed revision reads passed")
