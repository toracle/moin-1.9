"""Resolve page operations from a web request."""


def request_page_service(request):
    """Get the composed wiki service or adapt a legacy direct invocation."""
    service = getattr(request, 'page_service', None)
    if service is None:
        from MoinMoin.wiki_filesystem import FilesystemPageService

        service = FilesystemPageService(request.cfg)
    return service
