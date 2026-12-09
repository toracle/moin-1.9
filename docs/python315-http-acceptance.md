# Moin 1.9 HTTP acceptance and migration

A reader or editor should be able to use an installed Python 3.15 wiki over HTTP, with the same persisted content, access decisions, and client-visible responses as upstream 1.9.

## Development checks

Use `uv` and the tracked `uv.lock` to install the development tools and the S3 extra. The [Port checks workflow](../.github/workflows/port-checks.yml) uses Python 3.15.0rc2 for these checks and for the clean wheel installations.

```sh
uv sync --locked --extra s3 --python 3.15.0rc2
uv run --locked --extra s3 ruff check
uv run --locked --extra s3 ty check
audit_requirements=$(mktemp)
uv export --locked --extra s3 --no-emit-project --quiet --output-file "$audit_requirements"
uv run --locked --extra s3 pip-audit --require-hashes -r "$audit_requirements"
rm -f "$audit_requirements"
uv build --no-sources
```

Ruff and ty check the headless wiki entry point, its adapters, and the web page resolver. Ruff also checks the Python 3 headless and web-storage fixtures. The acceptance runners exercise the installed package against the Python 2.7 reference in Docker and the S3 extra against MinIO. `pip-audit` checks the hash-pinned development and S3 dependencies in the active Python environment. Its coverage excludes the bundled libraries and assets under `MoinMoin/support` and the web static tree, as well as the Docker image and the MinIO binary.

## Reproduce

Build and install the Python 3.15 wheel in a clean virtual environment using the [port plan](python315-port-plan.md). From that checkout, run:

```sh
bash docs/port-fixtures/acceptance.sh "$scratch/installed/bin/python" "$scratch/http-results"
```

The runner archives upstream `8c6341e92bce1049214cd3abfdd0f29351480176`. The pinned Python 2.7.18 Docker image runs with networking disabled and a read-only source mount. It creates one disposable legacy seed with synthetic accounts, a group, Unicode page revisions, a binary attachment, and a sync tag created through the original merge API. Both engines receive independent copies of that seed. Both serve the distributable `moin.wsgi` through the standard-library WSGI HTTP server on an ephemeral loopback port. The installed interpreter runs in isolation and the fixture verifies the import path is in its site-packages. A named synthetic wiki configuration enables XML-RPC and sets the front page and action prefix. A second profile restores the upstream XML-RPC exclusion. The mail-enabled profile runs Moin's configured sendmail command with a local file capture as its transport. The tests use no persistent wiki or external services.

The runner compares status, redirect location, media headers, selected HTML markers, exact raw and attachment bytes, XML-RPC values and faults, and SHA-256 manifests of current pointers, revision data, and attachments. Normalization removes the ephemeral origin from local redirects and search URLs, compares uncompressed binary differences, and omits timestamps from newly produced recent-change summaries. Dates read from the shared seed are compared exactly. Both engines must meet the assertions. The per-engine JSON inventories and results stay in the output directory.

The pinned Python 2.7.18 baseline and the Python 3.15 port passed 110 normal cases, 38 revision cases, two RPC-disabled cases, two local-mail cases, and three headless-edit reopen cases. All eight legacy reopen assertions passed. The runner also verifies direct Python reads, edits, and HTML fragments from the clean-installed wheel and exercises the filesystem and SQLite revision contracts. The S3 fixture runs separately with its extra installed.

After the installed run, the original WSGI engine reopens the port's browser edit, attachment upload, reverted and deleted pages, merged text, and sync tag, and reads the original Unicode revision. The reopen process uses a fresh derived-cache directory. The separate [migration round trip](port-fixtures/run.sh) also checks both runtime directions, including the legacy engine reopening a newly written XML-RPC2 revision.

## Direct Python revision reads

An embedding application supplies its existing initialized Moin configuration and authenticates identities at its own boundary. Use `None` for anonymous access. Use the account ID and authentication method verified by the application for authenticated access.

```python
from MoinMoin.wiki import AuthenticatedActor, Wiki

wiki = Wiki.from_filesystem(cfg)
actor = AuthenticatedActor(account_id, verified_auth_method)
current = wiki.read_revision("한글문서", actor=actor)
first = wiki.read_revision("한글문서", 1, actor=actor)
```

A `Revision` carries `number` and `text`. The API raises `ReadDenied` when the applicable policy denies access and `RevisionNotFound` when a permitted lookup finds no revision. The default file adapter reuses Moin's page, account and ACL implementations. Custom policy and group plugins using HTTP-specific context features are outside the verified headless profile. Embedders can supply a store and authorization policy using `Wiki(store, may_read=policy)`.

### Select storage at application startup

```python
from MoinMoin.wiki_bootstrap import FilesystemStorage, SQLiteStorage, build_wiki

# Pass one configured option from your application startup code.
storage = FilesystemStorage(cfg)
# For an existing initialized SQLite database, pass SQLiteStorage instead.
# storage = SQLiteStorage("wiki.sqlite3", may_read=read_policy, may_update=edit_policy)
wiki = build_wiki(storage)
current = wiki.read_revision("한글문서", actor=actor)
```

`build_wiki` uses the selected adapter without initializing or migrating stored data. `Wiki.from_store(store, may_read=policy)` accepts any `RevisionStore` with `read_revision` and `commit_revision`. The commit operation authorizes the edit and checks the expected revision against the state used to publish the new revision. The filesystem configuration supplies the existing Moin policy. SQLite settings take the application's read and edit policy callables. The application supplies its verified actor to each call.

Browser `raw` and XML-RPC `getPage` and `getPageVersion` use the same read operation with the original request's permission policy. The HTTP fixture checks request-dependent custom policy, underlay selection, numeric legacy revision selectors, browser CRLF and MIME, and RPC faults and binary payloads.

## Headless HTML fragments

```python
from MoinMoin.wiki_html import FilesystemHtmlRenderer

render_html = FilesystemHtmlRenderer(cfg, script_root="/wiki")
fragment = wiki.render_revision("한글문서", 1, actor=actor, renderer=render_html)
```

Supply the same filesystem configuration used to open the wiki. `script_root` sets the mount path for generated page links. Wiki authorizes the requested revision before passing its source to the renderer. `FilesystemHtmlRenderer` uses Moin's page formatter and checks included pages against the same actor's ACLs. The verified profile covers ordinary wiki text, headings, page links, and named `Include` pages. Render-cache writes are disabled for this headless presentation context. Some legacy parsers and plugins require HTTP or theme objects and remain specific to the web deployment.

A renderer is any callable that accepts `(page_name, revision, actor=actor)`. An embedding app can supply its own renderer for a custom store or for SQLite. XML-RPC HTML uses the same fragment capture with its existing request context, while the browser continues to render the full page and theme.

## Conditional Python edits

```python
saved = wiki.update_revision("한글문서", current.text + "An edit from Python.\n",
                             expected_revision=current.number, actor=actor,
                             comment="Update the wiki page")
```

The file adapter supports updates to existing, ordinary local revisions. It uses Moin's content-aware save policy and existing pre-save and post-save events. It checks the base revision under the same filesystem lock used by the browser and XML-RPC writers. `WriteDenied` reports policy denial, `RevisionConflict` provides expected and actual revision numbers, `SaveRejected` reports validation or pre-save veto, and `WriteFailed` reports a storage failure. Post-commit notification failures are logged and the committed revision is returned.

The acceptance run checks a real two-process race, a write through existing XML-RPC followed by a stale Python edit, and rejection before publication after an injected partial body write. Python 3.15 and the original Python 2.7 engine both view the resulting content through the browser and XML-RPC. Filesystem pointers, revision bodies, and edit logs retain their layout. A system crash or a partially failed append across the two independent legacy edit logs is outside the verified rollback behavior.

## Opt-in SQLite revisions

```python
from MoinMoin.wiki_sqlite import SQLiteStore

store = SQLiteStore("example-wiki.sqlite3")
store.initialize()
store.create_page("한글문서", "첫 번째 리비전\n")  # once, as the store owner

# This trusted local example uses one in-process identity.
editor = object()
wiki = store.as_wiki(
    may_read=lambda actor, page: actor is editor,
    may_update=lambda actor, page, current, text: actor is editor and current is not None,
)
current = wiki.read_revision("한글문서", actor=editor)
saved = wiki.update_revision("한글문서", "두 번째 리비전\n",
                             expected_revision=current.number, actor=editor)
```

`read_policy(actor, page_name)` guards current and historic reads. `edit_policy(actor, page_name, current_revision, proposed_text)` is evaluated with the current revision from this database inside its write transaction. Make the update decision using those arguments. Omitting the edit policy creates a read-only Wiki API. A store owner initializes the database and seeds pages through `SQLiteStore`.

The adapter stores Unicode page source, edit comments, and immutable revision history in one SQLite file. The highest committed revision is current. Each conditional edit acquires SQLite's writer lock before reading the current revision, applying the edit policy, and conditionally inserting the next revision. The adapter covers ordinary headless revisions. Moin's legacy file layout, underlay, ACL markup, and plugin behavior belong to the filesystem configuration. The shipped web and XML-RPC entry points continue to use that configuration. No file-wiki migration occurs when creating a SQLite store.

The acceptance suite checks the same reads, authorization outcomes, edits, and stale-revision conflict on both adapters. The SQLite fixture opens the database in a new Python process, exercises a two-connection race, and forces a statement failure after an insertion to verify that rollback leaves no orphan revision.

## Opt-in S3 revisions

Install the optional SDK with `pip install '.[s3]'` from the source checkout,
or install a built wheel with its `[s3]` extra. The base package can open
filesystem and SQLite wikis without the SDK.

```python
from MoinMoin.wiki_bootstrap import S3Storage, build_wiki
from MoinMoin.wiki_s3 import S3Store

bucket, prefix = "my-existing-bucket", "wiki-one"
# One-time provisioning by a trusted store owner.
S3Store(bucket, prefix=prefix).create_page("FrontPage", "Original text")

# The application supplies identities and authorization.
engine = build_wiki(S3Storage(
    bucket,
    prefix=prefix,
    may_read=lambda actor, page: actor in {"editor", "reader"},
    may_update=lambda actor, page, current, text: actor == "editor",
))
updated = engine.update_revision(
    "FrontPage", "Updated text", expected_revision=1, actor="editor",
)
assert engine.read_revision("FrontPage", actor="reader") == updated
```

The SDK uses its standard configuration and credentials. To supply a
preconfigured boto3 S3 client, pass `client=` when opening the store or
constructing `S3Storage`. Use a separate prefix for each wiki. This backend
implements ordinary headless page revisions. Browser and XML-RPC actions
still use their legacy filesystem profile.

For each page the store uses one `head` JSON object and immutable revision
objects keyed by write-attempt ID under `moin-revisions-v1/<page-name-hash>/`.
Creating an object uses `If-None-Match: *` and updating the head uses the
previous head's ETag with `If-Match`. Readers start from the head and only
see reachable revisions. A historical read takes one object read per step
back from the head. Operators should keep the prefix under the store's
exclusive write control and preserve all reachable revision objects. A
failed publication can leave an unreferenced candidate. The adapter does
not automatically delete candidates or committed history. An expiry policy
over the entire revision prefix would remove committed history too.

If acknowledgement of a head update is lost, the store inspects the head and
up to 64 subsequent commits to establish whether that attempt committed.
`WriteIndeterminate.attempt_id` identifies an attempt whose outcome could not
be established. A trusted caller can look it up using
`S3Store.committed_attempt(page_name, attempt_id)`. A missing match means
the attempt was absent from the history seen by that read. If a request is
still in flight, a later read can yield a different result.

The application needs `s3:GetObject` and `s3:PutObject` for its prefix and
`s3:ListBucket` on the bucket so the service distinguishes a missing key from
access denied. The bucket must support atomic conditional writes and
strongly consistent reads. Verify these operations before using an
S3-compatible provider.
[Amazon S3 conditional writes](https://docs.aws.amazon.com/AmazonS3/latest/userguide/conditional-writes.html)
· [Amazon S3 GetObject](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html)

Run `bash docs/port-fixtures/s3_acceptance.sh /path/to/installed/python` on
Linux x86_64 or aarch64 with the S3 extra installed. It checks the SHA-256 of
the official MinIO release binary and starts it as a disposable loopback
process. Set `MOIN_FIXTURE_MINIO_BINARY` to reuse a downloaded copy of the same
release. The fixture exercises a real two-client race, orphan visibility,
lost acknowledgements, and recovery. With six revisions, it checks that the
latest read takes two object requests and the oldest takes seven.

## Routes and discovery

| Route or dispatch path | Evidence |
| --- | --- |
| Root and page paths, UTF-8 names, canonical underscore redirect, missing page, GET and HEAD | HTTP status, content, redirect and ACL cases |
| Configured `/action/<name>/<page>?action=<name>` | Raw content through the configured prefix. Action selection still comes from the request arguments |
| Query/form dispatch and unknown actions | Normal reads, real submitted forms, and unknown action message |
| `/moin_static1911/*`, `/favicon.ico`, `/robots.txt` | HTTP assets with representative PNG, icon and robots response. Other assets and custom static mappings are untested |
| `/?action=xmlrpc2` and `/?action=xmlrpc` | XML-RPC2 API cases below, XML-RPC1 version and binary revision probes, and disablement of both routes |
| Dynamic wiki and shared action/XML-RPC plugins | One synthetic wiki-local plugin of each kind is discovered and invoked. Shared plugin directories, third-party plugins and name collisions are untested |
| Configuration and middleware | Single-wiki synthetic config, bundled static middleware, and default auth. A separate installed fixture verifies two farm hosts resolve distinct page services. Proxy rewriting, non-root WSGI mounts, host/crawler policies and surge controls remain untested |
| Alternate launchers | CGI, FastCGI, SCGI, AJP, and production mod_wsgi hosting remain untested. Coverage uses the shipped WSGI script with a loopback WSGI server |

The source inventory follows `wsgiapp.run` and `handle_action`, `action.names` plus the built-in action package, `wikiutil.getPlugins`, `XmlRpcBase.dispatch`, and `XmlRpc2`. Runtime captures confirm both engines discover the same names. The upstream source provides eight core action names and 51 action modules, with `refresh` in both lists. The enabled test configuration registers 57 action names including one fixture action, with `CopyPage` and `MyPages` still excluded. The XML-RPC surface has 34 methods and six shipped plugin names. The fixture adds one RPC plugin. `system_multicall` is exposed on the wire as `system.multicall`; the dispatcher normalizes dots to underscores.

WSGI applications share one filesystem page service per resolved wiki configuration. Browser rendering and editing, HTTP `raw`, and the XML-RPC source, HTML, and `putPage` methods use this service with the current request. The service keeps the legacy selectors, renderer, editor, drafts, and link-cache behavior. Other web actions, attachments, and configuration still use the filesystem profile. `Application(page_service_factory=...)` can supply the factory for a file-compatible service. The installed acceptance run records farm and application isolation, anonymous and authenticated reads, browser edits, and XML-RPC writes in `installed-web-storage.txt`.

## Action coverage

| Actions | Scenario or test limit |
| --- | --- |
| `show`, `recall`, `raw`, `format`, `content`, `print`, `refresh`, `goto` | Page rendering, raw carriage returns, old revision, plain text, content rendering, refresh and redirect |
| `diff`, `info` | Unicode revision diff and revision history |
| `AttachFile` | List, download, and multipart upload. Archive extraction, rename/move/delete UI, viewers and drawing editors are separate paths |
| `edit`, `RenamePage`, `revert`, `DeletePage`, `Save` | Ticketed browser content updates and lifecycle. Save checks downloadable name and raw bytes. Subpage mutations and GUI editor are untested |
| `newpage`, `supplementation` | Editor navigation. Template expansion and translated discussion names are untested |
| `fullsearch`, `LikePages`, `LocalSiteMap`, `links`, `titleindex` | Built-in search, link discovery and indexes. Xapian, full search options and large indexes are untested |
| `sitemap`, `rss_rc`, `sisterpages` | Site, feed and peer enumeration responses. Peer transport is untested |
| `login`, `logout`, `userprefs`, `bookmark`, `quicklink`, `quickunlink` | Local login form, cookie session/logout, preferences form and user-data updates. Settings submission and other preference plugins are untested |
| `subscribe`, `unsubscribe`, `SubscribeUser`, `recoverpass` | Mail-disabled behavior, subscription changes, authorized subscription form, local capture of recovery mail, token redemption and login with the new password. SMTP/Jabber notification delivery is untested |
| `backup`, `newaccount` | Default access gates, an authorized backup of one fixture file, and superuser creation of an account that can log in |
| `CopyPage`, `MyPages` | Default exclusions confirmed. Copy workflow and custom MyPages security policy are untested |
| `showtags` | Pre-existing legacy tag and newly written synchronization tag through the ordinary display action |
| `Load`, `PackagePages` | Browser upload of a Unicode page and ZIP export with its package manifest, selected page, and attachment. Package installation is untested |
| `Despam` | Untested bulk revert and spam cleanup workflow |
| `RenderAsDocbook`, `SlideShow`, `SpellCheck`, `chart` | Untested. Rendering/formatting fixtures, slideshow content, dictionary, and chart dependency/data are separate setups |
| `SyncPages`, `pollsistersites` | Untested. These actions initiate requests to another wiki; the direct sync API can use a local synthetic peer identity |
| `anywikidraw`, `twikidraw`, `fckdialog` | Untested legacy drawing clients and editor dialogs |
| `cache` | Untested. Requires an ordinary producer of a generated cache object and its emitted link |
| `language_setup` | Untested. System page package and superuser setup are outside the installed synthetic wiki |
| `serveopenid` | Untested external identity dependency and provider configuration |
| `thread_monitor`, `userprofile` | Untested maintenance and administrative surfaces. No thread dump or privileged profile mutation is requested by this fixture |
| `FixtureAction` | Temporary wiki-local plugin discovered and called through the normal dispatcher |

### Action subroutes

| Action selector | Discovered entries and limits |
| --- | --- |
| `AttachFile` `do` | `upload_form`, `upload`, and `get` exercised. `attachment_move`, `box`, `del`, `install`, `move`, `multifile`, `unzip`, and `view` remain untested |
| `backup` `do` | Form and `backup` download exercised |
| `cache` `do` | `get` and `remove` are untested. Each relies on an application-produced cache key |
| `fckdialog` `dialog` | `attachment`, `image`, `link`, `macro`, `macrolist`, and `pagelist` are inventoried as legacy editor UI |
| `userprefs` `sub` and `handler` | `prefs` form exercised. `changepass`, `notification`, `oid`, `oidserv`, `suid`, and settings submission handlers are untested |
| `recoverpass` form fields | Form display, `account_sendmail`, and token/password submission exercised with local mail capture |

## XML-RPC2 coverage

| Methods or plugins | Scenario or test limit |
| --- | --- |
| `getRPCVersionSupported`, `getMoinVersion`, `system.multicall` | Versions and authenticated call batching |
| `getAuthToken`, `applyAuthToken`, `deleteAuthToken`, `getUserProfile` | Good and bad credentials, scoped use, revocation, and stable profile fields. Dynamic token values are asserted and omitted from comparison |
| `getJabberAuthToken`, `getUserLanguageByJID`, `getBotTranslations` | Synthetic JID and configured shared secret, lookup fallback and shipped translation values. Live Jabber integration is untested |
| `getPage`, `getPageVersion`, `getPageHTML`, `getPageHTMLVersion`, `getPageInfo`, `getPageInfoVersion` | Unicode text and HTML, revision data, absent page and ACL faults |
| `getProcessingInstruction`, `getProcessingInstructionVersion` | Current and historical page metadata lookup |
| `getAllPages`, `getAllPagesEx`, `getRecentChanges`, `listLinks`, `searchPages`, `searchPagesEx` | Visible pages, revision option, recent edits, link data and built-in search |
| `putPage`, `renamePage`, `revertPage` | Persisted contents, rename provenance, revision recovery. The migration runner also checks denied writes |
| `listAttachments`, `getAttachment`, `putAttachment`, `deleteAttachment` | Listed names, exact binary bytes, upload and removal |
| `interwikiName`, `getDiff`, `mergeDiff` | Persisted identifier format, binary diff and unchanged fault, merge and sync tag. Multi-wiki negotiation and conflict resolution are untested |
| `HelloWorld`, `WhoAmI`, `UpdateGroup`, `putClientInfo` | Sample response, authenticated identity, group page mutation, and local usage log |
| `ProcessMail`, `RemoteScript` | Inventoried. The fixture excludes mail ingestion and remote script execution |
| `FixtureEcho`, unknown method | Temporary wiki-local plugin dispatch and the unknown-method fault |

Production follow-up requires a representative sanitized configuration and data copy, including deployed underlay, external authentication, custom plugins, and long-lived caches. The default fixture has no live wiki access or external side effects.

## Opt-in protected HTTP application

`WikiHttpApp` serves a limited read-only HTML profile over WSGI. Supply your
wiki, a credential verifier, and a session store when the server starts.
The credential verifier returns an `AuthenticatedActor` for an authenticated
account or `None` and enforces the deployment's sign-in rate limits.

```python
from MoinMoin.wiki import Wiki
from MoinMoin.wiki_http import WikiHttpApp
from MoinMoin.wiki_sessions import SQLiteSessionStore
from MoinMoin.wiki_sqlite import SQLiteStore

sessions = SQLiteSessionStore("/srv/wiki/sessions.sqlite3")
sessions.initialize()
wiki = Wiki.from_store(SQLiteStore("/srv/wiki/revisions.sqlite3"), may_read=may_read)
application = WikiHttpApp(wiki, authenticate, sessions,
                         origin="https://wiki.example", home_page="Home")
```

The example assumes an existing revision database and deployment-supplied
`authenticate(account, password)` and `may_read(actor, page)` functions. The
origin must match the browser-facing scheme, host and port. With a prefix such
as `/wiki`, set `script_root="/wiki"` and mount the WSGI app there. The server
supplies that prefix as `SCRIPT_NAME` and passes the remaining route in
`PATH_INFO`. Historical reads use `/pages/Home?rev=1`.

`installed-headless-http.txt` records the loopback WSGI check with SQLite
revisions and persisted sessions, injected fixture credentials, and
different Include visibility for two authenticated readers of the same URL.

### Conditional page edits

Set `allow_edits=True` on `WikiHttpApp` and supply a revision store
with a `may_update` policy to enable edits of existing pages. On
`/edit/<page>` the signed-in user loads the current source under the page
read policy. A same-origin POST submits that revision number and the new
source. The store evaluates the proposed write under its update policy and
checks the expected revision before committing. Successful edits redirect
to the page. A stale edit returns 409 and links to the latest revision. A
save whose result could not be confirmed returns 503 with the same link so
the user can check what persisted before submitting again.

The installed SQLite and MinIO fixtures submit the same base revision from
two independently configured handlers and check that a single edit becomes
current. The previous revision remains readable. The WSGI fixture also
checks the edit form and submission through loopback HTTP.

### API Gateway HTTP API v2 and S3 sessions

The [deployment guide](deployment-composition.md) compares storage and
transport choices and shows how to wire this integration manually or with SAM.

Compose the same application and add the Lambda transport at startup.
The transport itself needs no AWS SDK. Install `moin[s3]` when using
the S3 revision and session stores.

```python
import boto3

from MoinMoin.wiki_bootstrap import S3Storage, build_wiki
from MoinMoin.wiki_http import WikiHttpApp
from MoinMoin.wiki_lambda import LambdaHttpApp
from MoinMoin.wiki_s3_sessions import S3SessionStore

client = boto3.client("s3")
wiki = build_wiki(S3Storage(bucket, may_read, prefix="personal/wiki", client=client))
sessions = S3SessionStore(bucket, prefix="personal/wiki", client=client)
app = WikiHttpApp(wiki, authenticate, sessions, origin="https://wiki.example",
                 home_page="Home", script_root="/wiki")
handler = LambdaHttpApp(app)
```

Set `bucket`, the credential verifier and the page read policy at deployment.
Use an HTTP API Lambda proxy integration with payload format `2.0`. For
a custom-domain API mapping of `/wiki`, the client sees that prefix and
API Gateway supplies an integration-relative `rawPath` without it. Mount
and origin are fixed by deployment. Keep the browser-facing origin HTTPS
and allow Lambda invocations through the configured API Gateway integration.
The adapter passes the browser's `Origin` header through to the existing
POST check and does not derive the configured origin from forwarded headers.
[HTTP API payload format](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html)

Use a dedicated private bucket for the wiki. The read-only page profile
needs `s3:GetObject` on the revision namespace. Sessions need
`s3:GetObject`, `s3:PutObject` and `s3:DeleteObject` on the separate
`moin-sessions-v1/` namespace under the configured prefix. Grant
`s3:ListBucket` on the dedicated bucket so S3 can report missing keys as
404. S3 may return 403 for an absent key without this permission, and
the app treats that as backend failure. Configure lifecycle cleanup on
the session namespace according to the maximum session lifetime, including
noncurrent versions if bucket versioning is enabled. The application checks
expiry at request time and deletes the session on logout.
[S3 GetObject permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html)

The installed fixture exercises representative v2 event and response
payloads with SQLite. The MinIO fixture runs the same flow using two independent
clients and applications sharing S3 revisions and sessions. These fixtures
exercise local transport and persistence contracts. AWS IAM and the live
API Gateway integration require a separate deployment check.

### Bounded attachment downloads

Pass `attachment_store=FilesystemAttachmentStore("/srv/wiki/data/pages")`
to `WikiHttpApp` for the ordinary Moin data directory layout. Use a trusted
directory managed by the operator. The adapter reads regular files and
skips symlinks. For S3, pass `S3AttachmentStore(bucket,
prefix="personal/wiki", client=client)` from `MoinMoin.wiki_s3_attachments`.
The role needs `s3:GetObject` on the separate `moin-attachments-v1/` namespace
in addition to the bucket access described above. Use
`store.object_key(page_name, filename)` to provision attachment objects
with a trusted producer. Keep attachment objects private.

The supported markup is `[[attachment:filename|Label]]` for the page that
contains the link, including a page rendered via Include. The download
handler checks the current page ACL before opening the attachment. File
bytes are served as a download through the application, with a 1 MiB
limit to leave room for the buffered Lambda response after base64 encoding.
The original Moin attachment action serves the normal file deployment.

Back up the filesystem attachment tree with the page data. For S3, include
both revision and attachment namespaces in backup and restore validation.
The installed loopback and MinIO fixtures check a Unicode filename and
binary payload, denied access, missing and oversized attachments, and
storage failure. Live IAM, Lambda latency, and billing remain part of the
deployment check.
