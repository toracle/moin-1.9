"""Shared installed-wheel HTML profile checks for SQLite and MinIO."""

from pathlib import Path
import sys
import sysconfig

from MoinMoin import wiki, wiki_fragment

from headless_read import raises


ROOT = "Protected/위키"
CHILD = "Part/문서"
PRIVATE = "RestrictedName"
EDITOR = "fragment-editor"
READER = "fragment-reader"


def may_update(actor, *_):
    return actor == EDITOR


def seed_fragments(store):
    store.create_page(ROOT, """#acl PrivateAccount:read
## Hidden comment
= 첫 제목 & 설명 =
설명 [[Part/문서#Heading one|내부 링크]]와 [[https://example.org/page?q=1&k=2|외부 링크]]

<<Include(Part/문서)>>
<<Include(RestrictedName)>>
<<Include(AbsentName)>>
<<Include(Protected/위키)>>
""")
    store.commit_revision(ROOT, "Current root", 1, actor=EDITOR, comment="Update root")
    store.create_page(CHILD, "Previous section")
    store.commit_revision(CHILD, "== Current section ==\n<<Include(Protected/위키)>>\nPlain <tag> & text",
                          1, actor=EDITOR, comment="Update child")
    store.create_page(PRIVATE, "Private section body")


def verify_fragments(store):
    calls = []

    def may_read(actor, name):
        calls.append((actor, name))
        return actor == EDITOR or (actor == READER and name != PRIVATE)

    engine = wiki.Wiki.from_store(store, may_read=may_read)
    renderer = wiki_fragment.RevisionHtmlRenderer(engine.read_revision, script_root="/mounted-wiki/")
    reader_html = engine.render_revision(ROOT, 1, actor=READER, renderer=renderer)
    assert reader_html == (
        '<h1>첫 제목 &amp; 설명</h1>\n'
        '<p>설명 <a href="/mounted-wiki/Part/%EB%AC%B8%EC%84%9C#Heading%20one">내부 링크</a>와 '
        '<a href="https://example.org/page?q=1&amp;k=2">외부 링크</a></p>\n'
        '<h2>Current section</h2>\n<p>Plain &lt;tag&gt; &amp; text</p>'
    ), reader_html
    assert calls == [(READER, name) for name in (ROOT, CHILD, PRIVATE, "AbsentName")], calls
    assert engine.render_revision(ROOT, actor=READER, renderer=renderer) == "<p>Current root</p>"
    assert engine.render_revision(ROOT, 1, actor=EDITOR, renderer=renderer) == reader_html + "\n<p>Private section body</p>"
    raises(wiki.ReadDenied, engine.render_revision, ROOT, 1, actor=None, renderer=renderer)
    assert engine.render_revision(ROOT, 1, actor=READER, renderer=renderer) == reader_html
    assert Path(wiki_fragment.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    assert "MoinMoin.wsgiapp" not in sys.modules and "MoinMoin.web.contexts" not in sys.modules


def verify_renderer_limits():
    calls = []

    def read(name, *, actor):
        assert actor == EDITOR
        calls.append(name)
        if name == "Unavailable":
            raise OSError("Storage unavailable")
        return wiki.Revision(1, f"<<Include({int(name) + 1})>>")

    renderer = wiki_fragment.RevisionHtmlRenderer(read, page_url=lambda name: f"/mounted/pages?title={name}")
    links = wiki.Revision(1, "[[Title|Custom route]] [[./Title|Dot]] [[Parent/../Title|Parent]]")
    assert renderer(ROOT, links, actor=EDITOR) == '<p><a href="/mounted/pages?title=Title">Custom route</a> Dot Parent</p>'
    raises(ValueError, wiki_fragment.RevisionHtmlRenderer, read, script_root="//example.org")
    assert renderer(ROOT, wiki.Revision(1, "<<Include(1)>>"), actor=EDITOR) == ""
    assert calls == [str(number) for number in range(1, 8)], calls
    calls.clear()
    assert renderer(ROOT, wiki.Revision(1, "<<Include(1)>>\n" * 50), actor=EDITOR) == ""
    assert len(calls) == 32, calls
    raises(OSError, renderer, ROOT, wiki.Revision(1, "<<Include(Unavailable)>>"), actor=EDITOR)
