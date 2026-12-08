"""Render permitted revisions with the installed headless API."""

from pathlib import Path
import sys
import sysconfig

from MoinMoin import wiki, wiki_html
from MoinMoin.config.multiconfig import DefaultConfig

sys.path.insert(0, str(Path(__file__).resolve().parent))
from headless_edit import actor_at
from headless_read import persisted_files, raises, write_revisions
sys.path.pop(0)


def injected_renderer():
    class Store:
        def read_revision(self, name, number):
            assert (name, number) == ("Example", 1)
            return wiki.Revision(1, "Selected text")

    def renderer(page_name, revision, *, actor):
        return page_name, revision, actor

    engine = wiki.Wiki(Store(), may_read=lambda actor, name: actor == "reader")
    assert engine.render_revision("Example", 1, actor="reader", renderer=renderer) == (
        "Example", wiki.Revision(1, "Selected text"), "reader")
    raises(wiki.ReadDenied, engine.render_revision, "Hidden", actor=None, renderer=renderer)


def filesystem_fragment(directory):
    class Config(DefaultConfig):
        data_dir = str(directory)
        data_underlay_dir = None
        secrets = "Headless HTML synthetic fixture only"
        acl_rights_before = "FixtureEditor:read,write,admin"
        acl_rights_default = "All:read"
        cache_dir = str(directory / "cache" / "headless-html")

    write_revisions(directory, "Fragment", 2, {
        1: "= Earlier heading =\n[[PublicPart|Mounted link]]\n<<Include(PublicPart)>>\n<<Include(PrivatePart)>>\n",
        2: "Later body\n",
    })
    write_revisions(directory, "PublicPart", 1, {1: "Public included body\n"})
    write_revisions(directory, "PrivatePart", 1, {1: "#acl FixtureEditor:read All:\nPrivate included body\n"})
    before = persisted_files(directory)
    config = Config(__name__)
    engine = wiki.Wiki.from_filesystem(config)
    renderer = wiki_html.FilesystemHtmlRenderer(config, script_root="/mounted-wiki")
    editor = actor_at(directory, "FixtureEditor")
    public_html = engine.render_revision("Fragment", 1, actor=None, renderer=renderer)
    assert public_html.startswith("<div ") and 'id="content"' in public_html and "<html" not in public_html, public_html
    assert "Earlier heading" in public_html and "Later body" not in public_html, public_html
    assert 'href="/mounted-wiki/PublicPart"' in public_html, public_html
    assert "Public included body" in public_html and "Private included body" not in public_html, public_html
    editor_html = engine.render_revision("Fragment", 1, actor=editor, renderer=renderer)
    assert "Private included body" in editor_html, editor_html
    assert engine.render_revision("Fragment", 1, actor=None, renderer=renderer) == public_html
    assert "Later body" in engine.render_revision("Fragment", actor=None, renderer=renderer)
    raises(wiki.ReadDenied, engine.render_revision, "PrivatePart", actor=None, renderer=renderer)
    assert persisted_files(directory) == before, "HTML rendering changed persisted wiki files"


if __name__ == "__main__":
    directory = Path(sys.argv[1]).resolve()
    assert (directory / ".moin-http-fixture").is_file(), "expected a disposable legacy seed"
    assert Path(wiki_html.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    injected_renderer()
    filesystem_fragment(directory)
    assert "MoinMoin.wsgiapp" not in sys.modules
    assert "MoinMoin.web.contexts" not in sys.modules
    print("Headless HTML fragments, mounted links, and nested ACLs passed")
