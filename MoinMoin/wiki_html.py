"""HTML fragments from the existing Moin page parser and formatter."""

from functools import cached_property

# Initialize the bundled Werkzeug dependencies before importing the formatter.
from MoinMoin import web  # noqa: F401
from MoinMoin.Page import Page
from MoinMoin.formatter.text_html import Formatter
from MoinMoin.web.utils import UniqueIDGenerator
from MoinMoin.wiki_filesystem import _FilesystemContext


def capture_html_fragment(page):
    """Collect page content using the page's own output context."""
    return page.request.redirectedOutput(page.send_page, content_only=True)


class FilesystemHtmlRenderer:
    """Render ordinary markup against the same configured Moin filesystem wiki."""

    def __init__(self, cfg, *, script_root=''):
        self._cfg = cfg
        self._script_root = script_root.rstrip('/')

    def __call__(self, page_name, revision, *, actor):
        context = _FragmentContext(self._cfg, actor, page_name, self._script_root)
        page = Page(context, page_name, rev=revision.number)
        page.set_raw_body(revision.text, modified=True)
        return capture_html_fragment(page)


class _FragmentContext(_FilesystemContext):
    action = 'show'
    mode_getpagelinks = False
    _skip_render_cache = True

    def __init__(self, cfg, actor, page_name, script_root):
        super().__init__(cfg, actor)
        self.script_root = script_root
        self.uid_generator = UniqueIDGenerator(pagename=page_name)
        self._output_stack = []

    @cached_property
    def html_formatter(self):
        return Formatter(self)

    def redirect(self, file=None):
        """Redirect writes during a nested Include and restore them afterwards."""
        if file is None:
            self.write = self._output_stack.pop()
        else:
            self._output_stack.append(self.write)
            self.write = file.write
