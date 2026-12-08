"""Verify conditional edits on a disposable Python 2.7 wiki."""

from contextlib import ExitStack, contextmanager
from pathlib import Path
import codecs
import os
import shutil
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from unittest.mock import patch

from MoinMoin import wiki, wikiutil
from MoinMoin.config.multiconfig import DefaultConfig
from MoinMoin.events import Abort, PageChangedEvent, PagePreSaveEvent
from MoinMoin.security import Permissions

sys.path.insert(0, str(Path(__file__).resolve().parent))
from headless_read import persisted_files as manifest, raises as expect, write_revisions
sys.path.pop(0)


PAGE = "한글문서"
ACL = "#acl FixtureGroup:read,write All:\n"
UPDATED = ACL + "Headless edit from the installed Python library.\n"
INTERVENING = ACL + "The existing XML-RPC writer updated this page.\n"
COMMENT = "Headless edit comment"


class ContentPolicy(Permissions):
    def save(self, editor, newtext, rev, **options):
        return "Policy refusal" not in newtext and super().save(editor, newtext, rev, **options)


def config_at(directory, events=()):
    class Config(DefaultConfig):
        data_dir = str(directory)
        data_underlay_dir = None
        secrets = "Headless synthetic fixture only"
        acl_rights_before = "FixtureEditor:read,write,admin"
        acl_rights_default = "All:read"
        cache_dir = str(directory / "cache" / f"headless-edit-{os.getpid()}")
        SecurityPolicy = ContentPolicy

    cfg = Config(__name__)
    cfg.event_handlers += list(events)
    return cfg


def engine_at(directory, events=()):
    return wiki.Wiki.from_filesystem(config_at(directory, events))


def actor_at(directory, name):
    for profile in (directory / "user").iterdir():
        if profile.is_file() and f"name={name}" in profile.read_text(encoding="utf-8").splitlines():
            return wiki.AuthenticatedActor(profile.name, "given")
    raise AssertionError(f"missing legacy account {name}")


def page_directory(directory):
    return directory / "pages" / wikiutil.quoteWikinameFS(PAGE)


def verify(directory):
    notified = []

    def handler(event):
        if isinstance(event, PagePreSaveEvent) and "Pre-save veto" in event.new_text:
            return Abort("Test veto")
        if isinstance(event, PageChangedEvent):
            notified.append(event)
            raise RuntimeError("Synthetic post-commit notification failure")

    engine = engine_at(directory, (handler,))
    editor = actor_at(directory, "FixtureEditor")
    member = actor_at(directory, "FixtureMember")
    outsider = actor_at(directory, "FixtureOutsider")
    current = engine.read_revision(PAGE, actor=editor)
    assert current.number == 2

    write_revisions(directory, "HeadlessDeprecated", 1, {1: "#deprecated\nReason\n"})
    write_revisions(directory, "HeadlessDeleted", 2, {1: "Original\n"})
    before = manifest(directory)
    for page, expected in (("HeadlessMissing", 1), ("HeadlessDeprecated", 1), ("HeadlessDeleted", 2)):
        expect(wiki.SaveRejected, engine.update_revision, page, "New text\n",
               expected_revision=expected, actor=editor)
    expect(wiki.RevisionConflict, engine.update_revision, PAGE, UPDATED, expected_revision=1, actor=editor)
    expect(wiki.WriteDenied, engine.update_revision, PAGE, UPDATED, expected_revision=2, actor=outsider)
    expect(wiki.WriteDenied, engine.update_revision, PAGE, "#acl All:read\nChanged\n",
           expected_revision=2, actor=member)
    expect(wiki.WriteDenied, engine.update_revision, PAGE, ACL + "Policy refusal\n",
           expected_revision=2, actor=editor)
    expect(wiki.SaveRejected, engine.update_revision, PAGE, ACL + "Pre-save veto\n",
           expected_revision=2, actor=editor)

    open_codecs = codecs.open

    @contextmanager
    def fail_after_writing(stream):
        with stream:
            class PartialWrite:
                def write(self, data):
                    stream.write(data[:10])
                    raise OSError("injected content write failure")

            yield PartialWrite()

    def fail_one_revision(filename, mode='r', *args, **kwargs):
        stream = open_codecs(filename, mode, *args, **kwargs)
        if Path(filename) == page_directory(directory) / "revisions" / ".00000003.tmp" and mode == "xb":
            return fail_after_writing(stream)
        return stream

    with patch("MoinMoin.PageEditor.codecs.open", side_effect=fail_one_revision):
        expect(wiki.WriteFailed, engine.update_revision, PAGE, UPDATED, expected_revision=2, actor=editor)
    assert manifest(directory) == before
    assert not notified, "noncommitted edits emitted a post-save event"

    with TemporaryDirectory() as temporary:
        sibling = Path(temporary) / "race"
        shutil.copytree(directory, sibling)
        revision_race(sibling)

    saved = engine.update_revision(PAGE, UPDATED, expected_revision=2, actor=editor, comment=COMMENT)
    assert saved == wiki.Revision(3, UPDATED)
    assert len(notified) == 1
    reopened = engine_at(directory)
    assert reopened.read_revision(PAGE, actor=editor) == saved
    assert reopened.read_revision(PAGE, 2, actor=editor) == current
    local_log = page_directory(directory) / "edit-log"
    for path in (local_log, directory / "edit-log"):
        fields = path.read_text(encoding="utf-8").splitlines()[-1].split("\t")
        assert fields[1:4] == ["00000003", "SAVE", wikiutil.quoteWikinameFS(PAGE)], fields
        assert fields[6:] == [editor.account_id, "", COMMENT], fields


def revision_race(directory):
    command = [sys.executable, "-I", "-B", __file__, str(directory), "compete"]
    with ExitStack() as stack:
        jobs = [stack.enter_context(subprocess.Popen(
            command + [name], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
            for name in ("first", "second")]
        for job in jobs:
            assert job.stdout.readline() == "ready 2\n"
        for job in jobs:
            job.stdin.write("go\n")
            job.stdin.flush()
        outcomes = []
        for job in jobs:
            output, _ = job.communicate(timeout=20)
            assert job.returncode == 0
            outcomes.append(output.strip())
    assert sorted(outcomes) == ["conflict", "saved 3"], outcomes
    editor = actor_at(directory, "FixtureEditor")
    current = engine_at(directory).read_revision(PAGE, actor=editor)
    winner = ("first", "second")[outcomes.index("saved 3")]
    assert current == wiki.Revision(3, UPDATED + winner + "\n")
    assert sorted(path.name for path in (page_directory(directory) / "revisions").iterdir()) == [
        "00000001", "00000002", "00000003"]


def compete(directory, name):
    engine = engine_at(directory)
    editor = actor_at(directory, "FixtureEditor")
    current = engine.read_revision(PAGE, actor=editor)
    print(f"ready {current.number}", flush=True)
    assert sys.stdin.readline() == "go\n"
    try:
        saved = engine.update_revision(PAGE, UPDATED + name + "\n", expected_revision=current.number, actor=editor)
    except wiki.RevisionConflict:
        print("conflict")
    else:
        print(f"saved {saved.number}")


def verify_intervening_write(directory):
    engine = engine_at(directory)
    editor = actor_at(directory, "FixtureEditor")
    assert engine.read_revision(PAGE, actor=editor) == wiki.Revision(3, INTERVENING)
    before = manifest(directory)
    expect(wiki.RevisionConflict, engine.update_revision, PAGE, UPDATED, expected_revision=2, actor=editor)
    assert manifest(directory) == before


if __name__ == "__main__":
    directory = Path(sys.argv[1]).resolve()
    assert (directory / ".moin-http-fixture").is_file(), "expected a disposable legacy seed"
    assert Path(wiki.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    mode = sys.argv[2] if len(sys.argv) > 2 else "verify"
    if mode == "compete":
        compete(directory, sys.argv[3])
    elif mode == "intervened":
        verify_intervening_write(directory)
        print("Headless conditional edit rejected an intervening XML-RPC write")
    elif mode == "verify":
        verify(directory)
        print("Headless installed conditional edits passed")
    else:
        raise AssertionError(f"Unsupported test mode {mode}")
    assert "MoinMoin.wsgiapp" not in sys.modules
    assert "MoinMoin.web.contexts" not in sys.modules
