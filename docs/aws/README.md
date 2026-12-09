# Deploy Moin with AWS CloudFormation

[`wiki.yaml`](wiki.yaml) provisions an API Gateway HTTP API with a `$default`
stage and route, a Python 3.15 Lambda with payload format `2.0`, an execution
role, and a private, versioned S3 content bucket. Storage parameters select
the DynamoDB tables and permissions required by each configuration. The API
endpoint automatically configures the app's HTTPS origin.
[HTTP API Lambda integration](https://docs.aws.amazon.com/AWSCloudFormation/latest/TemplateReference/aws-resource-apigatewayv2-integration.html)

## Choose the storage configuration

Attachments stay in S3 for every combination. Run the helper with the
backend arguments in the table, or pass the same values directly as
`RevisionBackend` and `SessionBackend` to CloudFormation.

| Helper arguments | Page revisions | Sessions | Code to put in the Lambda ZIP |
| --- | --- | --- | --- |
| `s3 s3` (default) | S3 | S3 | [Built-in S3 handler example](../deployment-composition.md#assemble-the-lambda-handler) and your `site_policy.py` |
| `s3 dynamodb` | S3 | DynamoDB | S3 revision adapter and your `SessionStore` |
| `dynamodb s3` | DynamoDB | S3 | Your `RevisionStore` and the S3 session adapter |
| `dynamodb dynamodb` | DynamoDB | DynamoDB | Your `RevisionStore` and `SessionStore` |
| `dynamodb-s3 s3` | DynamoDB metadata, S3 bodies | S3 | Your hybrid `RevisionStore` and the S3 session adapter |
| `dynamodb-s3 dynamodb` | DynamoDB metadata, S3 bodies | DynamoDB | Your hybrid `RevisionStore` and `SessionStore` |

The template provisions infrastructure for the DynamoDB rows. Implement and
package the [DynamoDB adapters](../deployment-composition.md#where-dynamodb-fits)
before deploying one of them. Use a new stack for evaluating a different
backend. Plan data migration, backups and a cutover separately for an
existing wiki.

## Deploy from AWS CloudShell

Open **Bash** in the standard [AWS CloudShell](https://docs.aws.amazon.com/cloudshell/latest/userguide/getting-started.html)
environment in the same Region as your Lambda ZIP. With a deployment role
that can create the stack and its execution role, replace the example S3
bucket and object key below, then paste this one line. It fetches the
CloudFormation template from a pinned GitHub revision and uses the existing
Lambda ZIP, including your sign-in policy. The command needs no repository
checkout or local Python build.

```bash
(set -e; template=$(mktemp); trap 'rm -f -- "$template"' EXIT; curl -fsSL 'https://raw.githubusercontent.com/toracle/moin-1.9/5653a0295ecd0e8e7711955e9c0dbdfc2b696580/docs/aws/wiki.yaml' -o "$template"; aws cloudformation deploy --template-file "$template" --stack-name personal-wiki --capabilities CAPABILITY_IAM --no-fail-on-empty-changeset --parameter-overrides ArtifactBucket=my-private-artifacts ArtifactKey=moin-wiki/my-build.zip RevisionBackend=s3 SessionBackend=s3)
```

For another storage combination, change `RevisionBackend` and `SessionBackend`
to the values in the table and point `ArtifactKey` at a ZIP built for that
combination. Use a new object key when publishing changed code. If you still
need to build and upload the ZIP, follow the checkout instructions below.

## Deploy from a checkout

Use AWS CLI credentials for the intended account and Region, an existing
private S3 **artifact** bucket in that Region, and a Python 3.15 environment
with pip. Build on a Lambda-compatible Linux x86-64 environment if your
dependencies contain native code. Create a small app directory containing
`lambda_entry.py` with a `handler` callable, your deployment's `site_policy.py`,
and any other app modules it imports. The helper installs additional Python
dependencies from an optional `requirements.txt` in that directory. Include
only files meant for the deployment archive. Your identity source and upload
credentials belong in the deployment environment. [Lambda ZIP packaging](https://docs.aws.amazon.com/lambda/latest/dg/python-package.html)

From the repository root, run one command. Replace the artifact bucket and
path with yours. This builds a ZIP, uploads it under a key derived from the
ZIP's hash, and runs `aws cloudformation deploy`.

```sh
bash docs/aws/deploy.sh personal-wiki ap-northeast-2 my-private-artifacts ./wiki-app
```

For example, after adding a DynamoDB session adapter to your handler, use
`bash docs/aws/deploy.sh personal-wiki-ddb ap-northeast-2 my-private-artifacts ./wiki-app s3 dynamodb`.
For an editable deployment, prefix the command with `WIKI_ENABLE_EDITS=true`
and supply the update policy in your app. The default is read-only for page
revisions, with sign-in and logout enabled.

## After deployment

Inspect the resulting configuration and see the HTTPS entry point and data
resource names in the stack outputs. Use the same Region as the deployment.

```sh
aws cloudformation describe-stacks --stack-name personal-wiki \
  --query 'Stacks[0].Outputs' --output table
```

`ContentBucket` is the new wiki bucket, separate from the artifact bucket.
Run your provisioning code with a trusted operator identity to seed the
`Home` page for the selected revision adapter and upload any attachments.
For the S3 example, use `S3Store(content_bucket, prefix="personal/wiki")` and
call `create_page("Home", "= Home =")` once. Open `WikiUrl` to sign in and
follow the [deployment acceptance checks](../deployment-composition.md#verify-the-assembled-deployment).
The stack retains its bucket and table data on deletion or replacement.

## Wire a custom handler

The template gives the function `WIKI_BUCKET`, `WIKI_PREFIX`, `WIKI_ORIGIN`,
`WIKI_REVISION_BACKEND`, `WIKI_SESSION_BACKEND`, and `WIKI_ALLOW_EDITS`. It also
sets `WIKI_SESSION_TABLE` and `WIKI_REVISION_TABLE` when the associated table
exists. Use those names to compose your `WikiHttpApp` and wrap it with
`LambdaHttpApp` for the same browser-facing contract.

- The session table uses a string `digest` partition key and a numeric
  `expires_at` TTL in Unix seconds. The application checks expiry itself.
- The revision table uses string `page` and `item` keys. Define and preserve
  the conventions for the head and immutable numbered revision items in
  your adapter. Conditional writes require the edit parameter and your
  `may_update` policy.
- The hybrid store uses `personal/wiki/moin-revisions-v1/` for revision
  bodies. Use immutable object keys. Reconcile failed or uncertain writes
  and clean up unreferenced objects with a separate trusted process.

## Add an extension

Lambda runs the modules in the deployment artifact. To add Python code,
dependencies, or other assets, include them in the app directory or its
requirements and deploy a new artifact. The application filesystem is
read-only at runtime, with `/tmp` available for disposable data.
[Lambda ZIP packaging](https://docs.aws.amazon.com/lambda/latest/dg/python-package.html)

The supplied `WikiHttpApp` uses a fixed, limited renderer. For a custom
renderer, compose your own presentation
entry point and call `Wiki.render_revision(..., renderer=...)` so it receives
an authorized revision. Preserve per-request authorization for any Includes
or other lookups the renderer performs. If you want to install classic Moin
themes, macros, or plugins into the traditional wiki configuration, use the
classic WSGI deployment on a persistent host.
