# Moin 1.9 deployment compositions

Choose the web entry point, the revision store, the session store, and the
attachment store when you assemble the application. The classic wiki still
defaults to the configured filesystem and provides the original web UI and
plugin behavior. The opt-in `WikiHttpApp` has its own login, a limited HTML
renderer, and optional page edits and attachment downloads. The same app
can run as WSGI or behind API Gateway.

```text
Browser ── WSGI server ──────────────────┐
Browser ── API Gateway HTTP API ─ Lambda ├─ WikiHttpApp
                                        │   ├─ credential verifier + session store
                                        │   ├─ Wiki + page ACL policy + revision store
                                        │   └─ renderer + optional attachment store
Python caller ──────────────────────────────── Wiki + page ACL policy + revision store
```

## Pick a composition

| Use case | Entry point | Page revisions | Sessions | Attachments | Repository support |
| --- | --- | --- | --- | --- | --- |
| Existing Moin site | Classic Moin WSGI | Moin data directory | Classic Moin session configuration | Moin data directory | Default deployment |
| Embedded Python | `Wiki` | Filesystem, SQLite, or S3 | Caller supplies the actor | Caller can compose an `AttachmentReader` | Built-in adapters |
| Single-host headless web | `WikiHttpApp` via WSGI | Filesystem or SQLite | `SQLiteSessionStore` on persistent local disk | `FilesystemAttachmentStore`, or omit | Built-in adapters. The acceptance fixture uses SQLite for both databases. |
| Headless web with remote content | `WikiHttpApp` via WSGI | S3 | SQLite for one persistent host, or S3 for shared sessions | Filesystem on one persistent host, S3, or omit | Built-in adapters, assembled at startup |
| Serverless personal wiki | HTTP API v2 → `LambdaHttpApp` | S3 | S3 | S3, or omit | Built-in adapters. The integration fixture uses MinIO and API Gateway event payloads. |
| Serverless with table-backed sessions | Same Lambda entry point | S3 | DynamoDB | S3, or omit | Supply a `SessionStore` implementation |
| Serverless with table-backed revisions | Same Lambda entry point | DynamoDB, or DynamoDB metadata with S3 revision bodies | S3 or DynamoDB | S3, or omit | Supply a `RevisionStore` implementation and a `SessionStore` if using DynamoDB for sessions |

For a low-traffic personal wiki, the built-in cloud composition can share a
single private S3 bucket across the three stores. Each store gets its own
namespace. To change only session persistence, replace the `sessions` argument
to `WikiHttpApp`. To change only revision persistence, replace the store passed
to `Wiki.from_store`. SQLite and local files suit a persistent host. Lambda
`/tmp` is temporary and isolated per execution environment, so use it only for
disposable work. [Lambda ephemeral storage](https://docs.aws.amazon.com/lambda/latest/dg/configuration-ephemeral-storage.html)

## Start on one host

See the [port and migration guide](https://github.com/toracle/moin-1.9/blob/python315-port/docs/python315-http-acceptance.md#select-storage-at-application-startup)
for the `FilesystemStorage` and `SQLiteStorage` bootstrap options. To run
the headless app with SQLite, initialize a revision database with
`SQLiteStore.initialize()` and seed `Home` with `create_page()` from a trusted
provisioning process. Initialize a separate database with
`SQLiteSessionStore.initialize()`. Then pass the configured wiki, session
store, and your credential verifier to `WikiHttpApp` and mount it with WSGI.
Set `origin` to the public HTTPS origin and `script_root` to the mount path,
if any. WSGI supplies that mount as `SCRIPT_NAME` and passes the rest in
`PATH_INFO`.

The filesystem revision adapter uses the configured legacy read policy.
With SQLite or S3, supply `may_read(actor, page_name)` and, if enabling edits,
`may_update(actor, page_name, current_revision, proposed_text)`. Moving page
bytes to SQLite or S3 does not configure accounts, groups, or legacy page ACLs.
Use the deployment's authoritative identity and ACL sources for those policies.

## API Gateway HTTP API, Lambda, and S3

Use the [native CloudFormation template](https://github.com/toracle/moin-1.9/blob/python315-port/docs/aws/wiki.yaml)
and [one-command AWS CloudShell deployment](https://github.com/toracle/moin-1.9/tree/python315-port/docs/aws#deploy-from-aws-cloudshell)
to provision a stack using a prepared Lambda ZIP. The deployment guide lists
each S3 and DynamoDB combination and the adapter its handler must supply.

### Assemble the Lambda handler

The example uses a dedicated private bucket and a deployment-owned module
`site_policy.py`. Implement `authenticate(account, password)` in that module
using your configured identity source and sign-in rate limits. It returns a
trusted `AuthenticatedActor` or `None`. Implement `may_read` in the same module.

```python
# lambda_entry.py
import os

import boto3
import site_policy

from MoinMoin.wiki_bootstrap import S3Storage, build_wiki
from MoinMoin.wiki_http import WikiHttpApp
from MoinMoin.wiki_lambda import LambdaHttpApp
from MoinMoin.wiki_s3_attachments import S3AttachmentStore
from MoinMoin.wiki_s3_sessions import S3SessionStore

bucket = os.environ["WIKI_BUCKET"]
prefix = os.environ.get("WIKI_PREFIX", "personal/wiki")
revision_backend = os.environ.get("WIKI_REVISION_BACKEND", "s3")
session_backend = os.environ.get("WIKI_SESSION_BACKEND", "s3")
if (revision_backend, session_backend) != ("s3", "s3"):
    raise RuntimeError("this handler requires S3 revisions and sessions")
allow_edits = os.environ.get("WIKI_ALLOW_EDITS", "false") == "true"
client = boto3.client("s3")
wiki = build_wiki(S3Storage(
    bucket, site_policy.may_read, prefix=prefix, client=client,
    may_update=site_policy.may_update if allow_edits else None,
))
sessions = S3SessionStore(bucket, prefix=prefix, client=client)
attachments = S3AttachmentStore(bucket, prefix=prefix, client=client)
application = WikiHttpApp(
    wiki, site_policy.authenticate, sessions,
    origin=os.environ["WIKI_ORIGIN"], home_page="Home",
    script_root=os.environ.get("WIKI_SCRIPT_ROOT", ""),
    attachment_store=attachments, allow_edits=allow_edits,
)
handler = LambdaHttpApp(application)
```

Set the Lambda handler to `lambda_entry.handler`. Package the handler,
`site_policy.py` and its dependencies, and the checkout's `moin[s3]` package.
For example, from the repo root in a clean Python 3.15 build environment
matching the function architecture and OS, with both deployment modules in
the current directory, stage a ZIP or a SAM code directory as follows.

```sh
mkdir -p build/wiki-lambda
python -m pip install --target build/wiki-lambda '.[s3]'
cp lambda_entry.py site_policy.py build/wiki-lambda/
# Install any additional site_policy dependencies into the same directory.
```

Before serving traffic, use a trusted provisioning process to create `Home`
with `S3Store(bucket, prefix=prefix).create_page("Home", "= Home =")`. Seed
attachments with the keys returned by `S3AttachmentStore.object_key(page, filename)`.
The supplied composition reads existing pages by default. To enable editing
of existing pages, provide `site_policy.may_update` and set
`WIKI_ALLOW_EDITS=true`. A stale edit returns HTTP 409 and leaves
the winning revision and its history intact.

| S3 resource | Lambda execution role access |
| --- | --- |
| Bucket | `s3:ListBucket` on this dedicated bucket so missing keys can be distinguished from access failures |
| `<prefix>/moin-revisions-v1/*` | `s3:GetObject`. Add `s3:PutObject` when enabling edits. |
| `<prefix>/moin-sessions-v1/*` | `s3:GetObject`, `s3:PutObject`, `s3:DeleteObject` for sign-in, requests and sign-out |
| `<prefix>/moin-attachments-v1/*` | `s3:GetObject` when download support is configured |

Keep the bucket private and include any deployment-specific logging or KMS
permissions in the execution role. Provisioning uses a separate trusted
identity. With S3, apply session cleanup to the session namespace, including
noncurrent versions if bucket versioning is enabled. The app enforces session
expiry on each request. [S3 GetObject permissions](https://docs.aws.amazon.com/AmazonS3/latest/API/API_GetObject.html)

### Wire HTTP API manually or with SAM

Configure an API Gateway **HTTP API** with a Lambda proxy integration using
payload format **2.0**. A `$default` route forwards all app paths, including
`/login`, `/pages/<name>` and `/attachments/<name>`. Allow the API integration
to invoke the function. Set `WIKI_ORIGIN` to the browser-facing HTTPS scheme
and host, including the port if needed. For a custom-domain API mapping such
as `/wiki`, set `WIKI_SCRIPT_ROOT=/wiki`. API Gateway excludes the mapping
from v2 `rawPath`, while the app includes it in generated links and cookie
paths. [API Gateway HTTP API proxy payload](https://docs.aws.amazon.com/apigateway/latest/developerguide/http-api-develop-integrations-lambda.html)

AWS SAM can declare the same function and route. The following `template.yaml`
uses an existing bucket and execution role. The origin parameter belongs to
an existing custom domain, or can be set to the generated `execute-api` origin
shown in the `HttpApiOrigin` output. Add a custom-domain mapping separately
if you use `WikiScriptRoot`. The default route is inferred from the `HttpApi`
event. [SAM HTTP API event](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/sam-property-function-httpapi.html) · [Lambda Python runtimes](https://docs.aws.amazon.com/lambda/latest/dg/lambda-python.html)

```yaml
Transform: AWS::Serverless-2016-10-31
Parameters:
  WikiBucket: {Type: String}
  WikiOrigin: {Type: String}
  WikiScriptRoot: {Type: String, Default: ""}
  WikiExecutionRoleArn: {Type: String}
Resources:
  WikiFunction:
    Type: AWS::Serverless::Function
    Properties:
      Runtime: python3.15
      CodeUri: build/wiki-lambda/
      Handler: lambda_entry.handler
      Role: !Ref WikiExecutionRoleArn
      Environment:
        Variables:
          WIKI_BUCKET: !Ref WikiBucket
          WIKI_ORIGIN: !Ref WikiOrigin
          WIKI_SCRIPT_ROOT: !Ref WikiScriptRoot
      Events:
        WikiHttp:
          Type: HttpApi
Outputs:
  HttpApiOrigin:
    Value: !Sub "https://${ServerlessHttpApi}.execute-api.${AWS::Region}.${AWS::URLSuffix}"
```

After staging the code, use `sam validate --template-file template.yaml`,
then `sam deploy --guided --template-file template.yaml` in the target AWS
account and region. If you plan to use the generated origin, supply a
placeholder HTTPS origin such as `https://wiki.example` on the first deploy.
Then update the stack's `WikiOrigin` parameter to `HttpApiOrigin` before
opening the app. For a ZIP deployed without SAM, archive the **contents** of
`build/wiki-lambda/` so `lambda_entry.py` is at the archive root.

For each request the invoked function resolves the session, checks page
permissions, and generates the response. Includes use the same actor and
their own current ACL. Attachment downloads check the page's current ACL
before reading bytes, and the protected app sends `Cache-Control: private,
no-store`. Keep page and attachment objects private and preserve those
headers through any proxy. Two logged-in readers can receive different HTML
from the same URL.

## Where DynamoDB fits

**Sessions only.** Keep S3 for pages and attachments. Supply a custom
`SessionStore` with `create(digest, session)`, `get(digest)`, and
`delete(digest)`. Use the digest as the partition key, persist the actor and
expiry, and use conditional creation to avoid replacing an existing session.
Use strongly consistent reads on the base table so a new request observes a
completed logout. Use DynamoDB TTL for eventual cleanup and retain the
application's per-request expiry validation.
[DynamoDB read consistency](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/HowItWorks.ReadConsistency.html) · [DynamoDB TTL](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/TTL.html)

**Page revisions.** Pass your custom `RevisionStore` to
`Wiki.from_store(store, may_read=may_read)`. One design uses a page key, a
current-revision item, and immutable numbered revision items. An edit must
authorize the proposed write against the state it commits, compare the
expected revision, and publish the new revision and head together. DynamoDB
can do that with a conditional transaction for table-resident data. Preserve
current and historical reads, distinguish missing items from service
failures, and handle an uncertain write outcome explicitly.
[DynamoDB reads and transactions](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/read-write-operations.html)

**DynamoDB metadata with S3 bodies.** Each DynamoDB item is limited to 400 KB,
including attributes. A custom hybrid store can upload an immutable body to
S3 and use a DynamoDB conditional transaction to publish its reference and
update the head. That transaction covers DynamoDB items only. Define how to
reconcile uncertain commits, clean up unreferenced uploads safely, and back
up and restore the table and objects together. Either revision design can
keep attachments in S3 using the existing adapter.
[DynamoDB large items and S3](https://docs.aws.amazon.com/amazondynamodb/latest/developerguide/bp-use-s3-too.html)

DynamoDB adapters and their data migration are integration work. For any new
adapter, run the same login, logout, history, and concurrent-edit checks used
for the existing composition before enabling it for a wiki.

## Verify the assembled deployment

The [HTTP acceptance guide](https://github.com/toracle/moin-1.9/blob/python315-port/docs/python315-http-acceptance.md)
shows how to reproduce the repo's loopback WSGI, Lambda payload, SQLite and
MinIO checks. In an AWS sandbox, sign in from the browser and fetch the same
page as readers with different permissions. Confirm history, Include
visibility, and authorized and denied attachment downloads. Check that a
session works across independent Lambda execution environments and that
logout revokes it. If edits are enabled, submit two edits from the same base
revision and check that exactly one succeeds. These live checks cover the
role, API mapping, and cloud service configuration that local fixtures cannot
verify.
