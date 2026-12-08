"""Check the same headless revision contract on filesystem and SQLite."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
import sqlite3
import subprocess
import sys
import sysconfig
from tempfile import TemporaryDirectory
from threading import Barrier

from MoinMoin import wiki, wiki_bootstrap, wiki_sqlite

fixture_directory = str(Path(__file__).resolve().parent)
# The isolated interpreter omits the script directory from its import path.
sys.path.insert(0, fixture_directory)
from headless_edit import ACL, PAGE, actor_at, config_at  # noqa: E402
from headless_fragment import may_update as may_update_fragment  # noqa: E402
from headless_fragment import seed_fragments, verify_fragments, verify_renderer_limits  # noqa: E402
from headless_policy import READER, seed_protected_page, verify_protected_reads  # noqa: E402
from headless_read import raises  # noqa: E402
sys.path.remove(fixture_directory)


def contract(reopen, editor, outsider):
    engine = reopen()
    first = engine.read_revision(PAGE, 1, actor=editor)
    current = engine.read_revision(PAGE, actor=editor)
    assert first.number == 1 and current.number == 2 and first.text != current.text
    raises(wiki.RevisionNotFound, engine.read_revision, PAGE, 99, actor=editor)
    raises(wiki.ReadDenied, engine.read_revision, PAGE, 1, actor=outsider)
    text = ACL + "공통 저장소 계약\n"
    raises(wiki.WriteDenied, engine.update_revision, PAGE, text,
           expected_revision=2, actor=outsider)
    raises(wiki.WriteDenied, engine.update_revision, PAGE, text,
           expected_revision=1, actor=outsider)
    raises(wiki.SaveRejected, engine.update_revision, PAGE, "",
           expected_revision=2, actor=editor)
    raises(wiki.SaveRejected, engine.update_revision, PAGE, current.text,
           expected_revision=2, actor=editor)
    saved = engine.update_revision(PAGE, text, expected_revision=2, actor=editor,
                                   comment="Test the selected store")
    assert saved == wiki.Revision(3, text)
    try:
        engine.update_revision(PAGE, ACL + "Stale write\n", expected_revision=2, actor=editor)
    except wiki.RevisionConflict as conflict:
        assert (conflict.expected_revision, conflict.actual_revision) == (2, 3)
    else:
        raise AssertionError("a stale editor committed")

    engine = reopen()
    assert engine.read_revision(PAGE, actor=editor) == saved
    assert engine.read_revision(PAGE, 2, actor=editor) == current
    assert engine.read_revision(PAGE, 1, actor=editor) == first


def sqlite_contract(directory, first, current):
    db = directory / "new.sqlite3"
    store = wiki_sqlite.SQLiteStore(db)
    store.initialize()
    assert store.create_page(PAGE, first.text) == first
    seen = []

    def may_update(actor, page_name, current_revision, proposed_text):
        seen.append((actor, page_name, current_revision, proposed_text))
        return actor == "editor" and current_revision is not None

    def reopen():
        return wiki_bootstrap.build_wiki(wiki_bootstrap.SQLiteStorage(
            db,
            may_read=lambda actor, name: actor == "editor",
            may_update=may_update,
        ))

    engine = reopen()
    assert engine.update_revision(PAGE, current.text, expected_revision=1, actor="editor") == current
    contract(reopen, "editor", "outsider")
    expected = wiki.Revision(3, ACL + "공통 저장소 계약\n")
    assert ("editor", PAGE, expected, ACL + "Stale write\n") in seen
    read_only = wiki_bootstrap.build_wiki(wiki_bootstrap.SQLiteStorage(
        db, may_read=lambda actor, name: actor == "editor",
    ))
    raises(wiki.WriteDenied, read_only.update_revision, PAGE, "Forbidden\n",
           expected_revision=3, actor="editor")
    reopened = subprocess.run(
        [sys.executable, "-I", "-B", __file__, str(db), "reopen"],
        check=True, capture_output=True, text=True, timeout=20,
    )
    assert reopened.stdout == f"{expected.number}\n{expected.text}"
    assert not (directory / "data").exists()


def reopen_database(db):
    engine = wiki_sqlite.SQLiteStore(db).as_wiki(may_read=lambda actor, name: actor == "editor")
    saved = engine.read_revision(PAGE, actor="editor")
    print(saved.number)
    print(saved.text, end="")


def protected_reads(directory):
    db = directory / "policy.sqlite3"
    store = wiki_sqlite.SQLiteStore(db, may_update=lambda actor, *_: actor == READER)
    store.initialize()
    seed_protected_page(store)
    verify_protected_reads(
        wiki_sqlite.SQLiteStore(db),
        wiki_sqlite.SQLiteStore(directory / "absent.sqlite3"),
        sqlite3.OperationalError,
    )


def rendered_fragments(directory):
    db = directory / "fragment.sqlite3"
    store = wiki_sqlite.SQLiteStore(db, may_update=may_update_fragment)
    store.initialize()
    seed_fragments(store)
    verify_fragments(wiki_sqlite.SQLiteStore(db))
    verify_renderer_limits()


def rollback_and_race(directory):
    db = directory / "race.sqlite3"
    store = wiki_sqlite.SQLiteStore(db)
    store.initialize()
    start = store.create_page(PAGE, "First revision\n")

    def may_update(actor, page_name, current, proposed_text):
        return actor == "editor" and current is not None

    def open_wiki():
        return wiki_bootstrap.build_wiki(wiki_bootstrap.SQLiteStorage(
            db,
            may_read=lambda actor, name: actor == "editor",
            may_update=may_update,
        ))

    with closing(sqlite3.connect(db)) as connection:
        # RAISE(FAIL) leaves the INSERT's effects pending until rollback.
        connection.execute("""
            CREATE TRIGGER fail_after_insert AFTER INSERT ON wiki_revision
            WHEN NEW.number = 2
            BEGIN SELECT RAISE(FAIL, 'synthetic write failure'); END
        """)
    engine = open_wiki()
    raises(wiki.WriteFailed, engine.update_revision, PAGE, "Must roll back\n",
           expected_revision=1, actor="editor")
    assert open_wiki().read_revision(PAGE, actor="editor") == start
    raises(wiki.RevisionNotFound, open_wiki().read_revision, PAGE, 2, actor="editor")
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("DROP TRIGGER fail_after_insert")

    ready = Barrier(2)

    def compete(text):
        contender = open_wiki()
        base = contender.read_revision(PAGE, actor="editor")
        assert base == start
        ready.wait(timeout=10)
        try:
            return contender.update_revision(PAGE, text, expected_revision=base.number,
                                             actor="editor")
        except wiki.RevisionConflict as conflict:
            return conflict.expected_revision, conflict.actual_revision

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(compete, ("First editor\n", "Second editor\n")))
    winner = open_wiki().read_revision(PAGE, actor="editor")
    assert winner.number == 2 and winner.text in ("First editor\n", "Second editor\n")
    assert outcomes.count(winner) == 1 and outcomes.count((1, 2)) == 1
    raises(wiki.RevisionNotFound, open_wiki().read_revision, PAGE, 3, actor="editor")


def verify(seed):
    assert (seed / ".moin-http-fixture").is_file(), "expected a disposable legacy seed"

    def open_filesystem():
        return wiki_bootstrap.build_wiki(wiki_bootstrap.FilesystemStorage(config_at(seed)))

    filesystem = open_filesystem()
    editor = actor_at(seed, "FixtureEditor")
    outsider = actor_at(seed, "FixtureOutsider")
    first = filesystem.read_revision(PAGE, 1, actor=editor)
    current = filesystem.read_revision(PAGE, actor=editor)
    contract(open_filesystem, editor, outsider)
    with TemporaryDirectory() as temporary:
        directory = Path(temporary)
        sqlite_contract(directory, first, current)
        protected_reads(directory)
        rendered_fragments(directory)
        rollback_and_race(directory)
    print("Filesystem and SQLite bootstrap, protected reads, HTML, process reopen, race, and rollback passed")


if __name__ == "__main__":
    path = Path(sys.argv[1]).resolve()
    assert Path(wiki_sqlite.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    if sys.argv[2:] == ["reopen"]:
        reopen_database(path)
    else:
        verify(path)
    assert "MoinMoin.wsgiapp" not in sys.modules
    assert "MoinMoin.web.contexts" not in sys.modules
