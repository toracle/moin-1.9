"""Filesystem adapter for Moin 1.9 page revisions and their ACLs."""

from functools import cached_property, partial
from io import StringIO
import re

from MoinMoin import i18n, user
from MoinMoin.Page import Page, RootPage
from MoinMoin.util.clock import Clock
from MoinMoin.wiki import (
    AuthenticatedActor, ReadDenied, Revision, RevisionConflict, RevisionNotFound,
    SaveRejected, Wiki, WriteDenied, WriteFailed,
)


class FilesystemStore:
    def __init__(self, cfg, *, context=None):
        self.cfg = cfg
        self._context = context

    def may_read(self, actor, page_name):
        return _FilesystemContext(self.cfg, actor).user.may.read(page_name)

    def read_revision(self, page_name, number, *, context=None):
        if context is None:
            context = self._context if self._context is not None else _FilesystemContext(self.cfg)
        page = Page(context, page_name)
        _, number, exists = page.get_rev(rev=number or 0)
        if not exists:
            return None
        page.rev = number
        return Revision(number, page.get_raw_body())

    def commit_revision(self, page_name, text, expected_revision, *, actor, comment):
        from MoinMoin.PageEditor import PageEditor

        context = _FilesystemContext(self.cfg, actor)
        try:
            editor = PageEditor(context, page_name, do_editor_backup=False)
            number, text = editor.saveRevision(text, expected_revision, comment=comment)
        except ReadDenied as exc:
            raise WriteDenied(*exc.args) from exc
        except PageEditor.AccessDenied as exc:
            raise WriteDenied(exc.message) from exc
        except PageEditor.EditConflict as exc:
            raise RevisionConflict(*exc.message) from exc
        except PageEditor.CouldNotLock as exc:
            raise WriteFailed(exc.message) from exc
        except OSError as exc:
            raise WriteFailed(str(exc)) from exc
        except PageEditor.SaveError as exc:
            raise SaveRejected(exc.message) from exc
        return Revision(number, text)

    update_revision = commit_revision


class FilesystemPageService:
    """Operate on file-backed pages using the caller's request context."""

    def __init__(self, cfg):
        self._store = FilesystemStore(cfg)
        self._wiki = Wiki(self._store, may_read=lambda actor, name: actor.may.read(name))

    def read_revision(self, request, page_name, number):
        # Keep legacy selectors and the metadata context used by Page.get_rev.
        reader = partial(self._store.read_revision, context=request)
        return self._wiki._read_revision(page_name, number, actor=request.user, reader=reader)

    def show_page(self, request, page_name, *, number=0, formatter=None, **options):
        """Render a page, including the legacy theme and status handling."""
        Page(request, page_name, rev=number, formatter=formatter).send_page(**options)

    def read_html(self, request, page_name, number):
        """Return an authorized page fragment in the request's rendering context."""
        if not request.user.may.read(page_name):
            raise ReadDenied(page_name)
        page = Page(request, page_name, rev=0 if number is None else number)
        if not page.exists():
            raise RevisionNotFound(page_name, number)

        from MoinMoin.wiki_html import capture_html_fragment

        return capture_html_fragment(page)

    def open_editor(self, request, page_name, *, graphical=False, **options):
        """Create an editor for this request's drafts, conflicts, and saves."""
        if graphical:
            from MoinMoin.PageGraphicalEditor import PageGraphicalEditor

            return PageGraphicalEditor(request, page_name, **options)

        from MoinMoin.PageEditor import PageEditor

        return PageEditor(request, page_name, **options)


def request_page_service(request):
    """Compatibility entry point for existing callers of the file profile."""
    from MoinMoin.web.pages import request_page_service as resolve_page_service

    return resolve_page_service(request)


def read_request_revision(request, page_name, number):
    """Use an existing request's policy and legacy revision selector."""
    return request_page_service(request).read_revision(request, page_name, number)


class _FilesystemContext:
    """The non-HTTP inputs used by Page, User and the wiki group formatter."""

    page = None
    remote_addr = ''
    isSpiderAgent = False
    url = ''

    def __init__(self, cfg, actor=None):
        self.cfg = cfg
        self.actor = actor
        self.rootpage = RootPage(self)
        self.clock = Clock()
        self.lang = cfg.language_default or 'en'
        self.pragma = {}
        self.form = {}
        self.values = {}

    @cached_property
    def user(self):
        if i18n.wikiLanguages() is None:
            i18n.i18n_init(self)
        if self.actor is None:
            return user.User(self, auth_method='request:invalid')
        if not isinstance(self.actor, AuthenticatedActor):
            raise TypeError("filesystem actor must be an AuthenticatedActor or None")
        account_id = self.actor.account_id
        if not isinstance(account_id, str) or not re.fullmatch(r'\d+\.\d+(\.\d+)?', account_id):
            raise ReadDenied("invalid account ID for actor")
        account = user.User(self, id=account_id, auth_method=self.actor.auth_method)
        if not account.valid:
            raise ReadDenied("no active account for actor")
        return account

    @cached_property
    def groups(self):
        return self.cfg.groups(self)

    @cached_property
    def dicts(self):
        return self.cfg.dicts(self)

    def setPragma(self, key, value):
        self.pragma[key.lower()] = value

    def getPragma(self, key, defval=None):
        return self.pragma.get(key.lower(), defval)

    def getText(self, text, **kwargs):
        return i18n.getText(text, self, self.lang, **kwargs)

    def setContentLanguage(self, lang):
        self.current_lang = self.content_lang = lang

    def redirectedOutput(self, function, *args, **kwargs):
        with StringIO() as output:
            previous = getattr(self, 'write', None)
            self.write = output.write
            try:
                function(*args, **kwargs)
                return output.getvalue()
            finally:
                if previous is None:
                    del self.write
                else:
                    self.write = previous
