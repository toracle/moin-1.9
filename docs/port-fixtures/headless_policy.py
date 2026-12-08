"""Shared installed-wheel read and render contract for protected revisions."""

from MoinMoin import wiki

from headless_read import raises


PAGE = "Protected/공통 리비전"
READER = "fixture-reader"
EARLIER = wiki.Revision(1, "이전 본문\n")
CURRENT = wiki.Revision(2, "현재 본문\n")


def seed_protected_page(store):
    assert store.create_page(PAGE, EARLIER.text) == EARLIER
    assert store.commit_revision(
        PAGE, CURRENT.text, EARLIER.number, actor=READER, comment="Shared fixture",
    ) == CURRENT


def verify_protected_reads(store, failed_store, failure_type):
    calls = []

    def may_read(actor, name):
        calls.append(("policy", actor, name))
        return actor == READER

    def renderer(name, revision, *, actor):
        calls.append(("render", actor, name, revision))
        return name, revision, actor

    def open_wiki(selected_store):
        class ObservedStore:
            def read_revision(self, name, number):
                calls.append(("store", name, number))
                return selected_store.read_revision(name, number)

        return wiki.Wiki(ObservedStore(), may_read=may_read)

    engine = open_wiki(store)
    for number, revision in ((None, CURRENT), (1, EARLIER)):
        calls.clear()
        assert engine.render_revision(PAGE, number, actor=READER, renderer=renderer) == (
            PAGE, revision, READER,
        )
        assert calls == [("policy", READER, PAGE), ("store", PAGE, number), ("render", READER, PAGE, revision)]

        calls.clear()
        raises(wiki.ReadDenied, engine.render_revision, PAGE, number, actor="outsider", renderer=renderer)
        assert calls == [("policy", "outsider", PAGE)]

    for name, number in ((PAGE, 3), (PAGE + "/Missing", None)):
        calls.clear()
        raises(wiki.RevisionNotFound, engine.render_revision, name, number, actor=READER, renderer=renderer)
        assert calls == [("policy", READER, name), ("store", name, number)]

    calls.clear()
    raises(failure_type, open_wiki(failed_store).render_revision, PAGE, actor=READER, renderer=renderer)
    assert calls == [("policy", READER, PAGE), ("store", PAGE, None)]
