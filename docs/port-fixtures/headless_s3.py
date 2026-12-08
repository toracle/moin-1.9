"""Exercise the installed S3 revision adapter against disposable MinIO."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sys
import sysconfig
from threading import Barrier
from time import sleep

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError, ConnectionClosedError, EndpointConnectionError
from botocore.stub import Stubber

from MoinMoin import wiki, wiki_bootstrap, wiki_s3, wiki_s3_sessions
from MoinMoin.wiki_sessions import Session

sys.path.insert(0, str(Path(__file__).resolve().parent))
from headless_fragment import may_update as may_update_fragment  # noqa: E402
from headless_fragment import seed_fragments, verify_fragments  # noqa: E402
from headless_lambda import can_edit as can_edit_lambda  # noqa: E402
from headless_lambda import seed as seed_lambda, verify as verify_lambda  # noqa: E402
from headless_lambda import verify_edits as verify_lambda_edits  # noqa: E402
from headless_policy import READER, seed_protected_page, verify_protected_reads  # noqa: E402
sys.path.pop(0)


BUCKET = "moin-revision-fixture"
PAGE = "문서/Revision test"
ORIGINAL = "첫 번째 리비전\n"
EDITOR = "editor"


def client_at(endpoint):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        region_name="us-east-1",
        aws_access_key_id="fixtureadmin",
        aws_secret_access_key="fixturepassword",
        config=Config(proxies={}, connect_timeout=1, read_timeout=5, retries={"total_max_attempts": 1}),
    )


def wait_until_ready(client):
    for attempt in range(40):
        try:
            client.list_buckets()
            return
        except (ConnectionClosedError, EndpointConnectionError):
            if attempt == 39:
                raise
            sleep(0.25)


def expect(error_type, callback, *args, **kwargs):
    try:
        callback(*args, **kwargs)
    except error_type as error:
        return error
    raise AssertionError(f"expected {error_type.__name__}")


def may_update(actor, name, current, text):
    assert name == PAGE
    return actor == EDITOR and current is not None and text != "refused"


def build(client, prefix, policy=may_update):
    return wiki_bootstrap.build_wiki(wiki_bootstrap.S3Storage(
        BUCKET, may_read=lambda actor, name: actor == EDITOR,
        may_update=policy, prefix=prefix, client=client,
    ))


def seed(client, prefix):
    owner = wiki_s3.S3Store(BUCKET, prefix=prefix, client=client)
    assert owner.create_page(PAGE, ORIGINAL) == wiki.Revision(1, ORIGINAL)
    expect(wiki.SaveRejected, owner.create_page, PAGE, "duplicate")
    return owner


class ObserveHead:
    def __init__(self, client, publish, fetch=None):
        self.client = client
        self.publish = publish
        self.fetch = fetch

    def put_object(self, **request):
        if request["Key"].endswith("/head"):
            return self.publish(request)
        return self.client.put_object(**request)

    def get_object(self, **request):
        if self.fetch is not None:
            self.fetch(request)
        return self.client.get_object(**request)


def revisions(endpoint):
    prefix = "ordinary"
    client = client_at(endpoint)
    owner = seed(client, prefix)
    engine = build(client, prefix)
    expect(wiki.ReadDenied, engine.read_revision, PAGE, actor=None)
    expect(wiki.RevisionNotFound, engine.read_revision, PAGE + " missing", actor=EDITOR)
    expect(wiki.WriteDenied, engine.update_revision, PAGE, " outsider", actor=None, expected_revision=1)
    expect(wiki.WriteDenied, engine.update_revision, PAGE, "refused", actor=EDITOR, expected_revision=1)
    expect(wiki.WriteDenied, build(client, prefix, policy=None).update_revision,
           PAGE, "read-only", actor=EDITOR, expected_revision=1)
    assert engine.update_revision(PAGE, "두 번째\n", actor=EDITOR, expected_revision=1) == wiki.Revision(2, "두 번째\n")
    error = expect(wiki.RevisionConflict, engine.update_revision, PAGE, "stale", actor=EDITOR, expected_revision=1)
    assert (error.expected_revision, error.actual_revision) == (1, 2)
    expect(wiki.SaveRejected, engine.update_revision, PAGE, "두 번째\n", actor=EDITOR, expected_revision=2)
    reopened = build(client_at(endpoint), prefix)
    assert reopened.read_revision(PAGE, 1, actor=EDITOR) == wiki.Revision(1, ORIGINAL)
    assert reopened.read_revision(PAGE, actor=EDITOR) == wiki.Revision(2, "두 번째\n")
    expect(wiki.RevisionNotFound, reopened.read_revision, PAGE, 3, actor=EDITOR)
    assert owner.read_revision(PAGE, None) == wiki.Revision(2, "두 번째\n")


def protected_reads(endpoint):
    prefix = "protected"
    seed_protected_page(wiki_s3.S3Store(
        BUCKET, prefix=prefix, client=client_at(endpoint), may_update=lambda actor, *_: actor == READER,
    ))
    verify_protected_reads(
        wiki_s3.S3Store(BUCKET, prefix=prefix, client=client_at(endpoint)),
        wiki_s3.S3Store(BUCKET + "-absent", prefix=prefix, client=client_at(endpoint)),
        OSError,
    )


def rendered_fragments(endpoint):
    prefix = "fragment"
    seed_fragments(wiki_s3.S3Store(
        BUCKET, prefix=prefix, client=client_at(endpoint), may_update=may_update_fragment,
    ))
    verify_fragments(wiki_s3.S3Store(BUCKET, prefix=prefix, client=client_at(endpoint)))


def race(endpoint):
    prefix = "concurrent"
    seed(client_at(endpoint), prefix)
    ready = Barrier(2, timeout=10)

    def compete(text):
        client = client_at(endpoint)

        def publish(request):
            ready.wait()
            return client.put_object(**request)

        engine = build(ObserveHead(client, publish), prefix)
        try:
            return engine.update_revision(PAGE, text, actor=EDITOR, expected_revision=1)
        except wiki.RevisionConflict as error:
            return error.actual_revision

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(compete, ("writer one", "writer two")))
    winners = [outcome for outcome in outcomes if isinstance(outcome, wiki.Revision)]
    assert len(winners) == 1 and 2 in outcomes
    engine = build(client_at(endpoint), prefix)
    assert engine.read_revision(PAGE, 2, actor=EDITOR) == winners[0]
    assert engine.read_revision(PAGE, 1, actor=EDITOR) == wiki.Revision(1, ORIGINAL)
    expect(wiki.RevisionNotFound, engine.read_revision, PAGE, 3, actor=EDITOR)


def failed_publication(endpoint):
    prefix = "failed-publication"
    client = client_at(endpoint)
    seed(client, prefix)

    def forbid(request):
        assert "IfMatch" in request
        raise ClientError({"Error": {"Code": "AccessDenied"}, "ResponseMetadata": {"HTTPStatusCode": 403}}, "PutObject")

    engine = build(ObserveHead(client, forbid), prefix)
    expect(wiki.WriteFailed, engine.update_revision, PAGE, "orphan", actor=EDITOR, expected_revision=1)
    keys = client.list_objects_v2(Bucket=BUCKET, Prefix=prefix + "/")["Contents"]
    assert len(keys) == 3  # one head, one committed revision, one abandoned candidate
    reopened = build(client_at(endpoint), prefix)
    assert reopened.read_revision(PAGE, actor=EDITOR) == wiki.Revision(1, ORIGINAL)
    expect(wiki.RevisionNotFound, reopened.read_revision, PAGE, 2, actor=EDITOR)
    assert reopened.update_revision(PAGE, "committed", actor=EDITOR, expected_revision=1) == wiki.Revision(2, "committed")
    assert reopened.read_revision(PAGE, 2, actor=EDITOR) == wiki.Revision(2, "committed")


def lost_ack(endpoint):
    prefix = "lost-ack"
    client = client_at(endpoint)
    seed(client, prefix)
    other = build(client_at(endpoint), prefix)

    def publish(request):
        client.put_object(**request)
        other.update_revision(PAGE, "successor", actor=EDITOR, expected_revision=2)
        raise ConnectionClosedError(endpoint_url=endpoint)

    engine = build(ObserveHead(client, publish), prefix)
    written = engine.update_revision(PAGE, "lost acknowledgement", actor=EDITOR, expected_revision=1)
    assert written == wiki.Revision(2, "lost acknowledgement")
    assert other.read_revision(PAGE, actor=EDITOR) == wiki.Revision(3, "successor")
    assert other.read_revision(PAGE, 2, actor=EDITOR) == written


def retry_and_reconcile(endpoint):
    prefix = "retry"
    client = client_at(endpoint)
    seed(client, prefix)
    requests = []

    def publish(request):
        requests.append(request)
        if len(requests) == 1:
            raise ConnectionClosedError(endpoint_url=endpoint)
        return client.put_object(**request)

    engine = build(ObserveHead(client, publish), prefix)
    assert engine.update_revision(PAGE, "retry", actor=EDITOR, expected_revision=1) == wiki.Revision(2, "retry")
    assert len(requests) == 2 and requests[0] == requests[1]

    published = False

    def lose_ack(request):
        nonlocal published
        client.put_object(**request)
        published = True
        raise ConnectionClosedError(endpoint_url=endpoint)

    def lose_read(request):
        if published and request["Key"].endswith("/head"):
            raise ConnectionClosedError(endpoint_url=endpoint)

    engine = build(ObserveHead(client, lose_ack, lose_read), prefix)
    error = expect(wiki.WriteIndeterminate, engine.update_revision, PAGE, "uncertain", actor=EDITOR, expected_revision=2)
    owner = wiki_s3.S3Store(BUCKET, prefix=prefix, client=client_at(endpoint))
    assert owner.committed_attempt(PAGE, error.attempt_id) == wiki.Revision(3, "uncertain")


def history_read_cost(endpoint):
    prefix = "history-cost"
    client = client_at(endpoint)
    seed(client, prefix)
    writer = build(client, prefix)
    for number in range(2, 7):
        writer.update_revision(PAGE, f"revision {number}", actor=EDITOR, expected_revision=number - 1)

    requests = []
    observed = ObserveHead(client, lambda request: client.put_object(**request), requests.append)
    reader = build(observed, prefix)
    assert reader.read_revision(PAGE, actor=EDITOR) == wiki.Revision(6, "revision 6")
    latest = len(requests)
    requests.clear()
    assert reader.read_revision(PAGE, 1, actor=EDITOR) == wiki.Revision(1, ORIGINAL)
    oldest = len(requests)
    assert (latest, oldest) == (2, 7)
    print(f"Six-revision MinIO history: latest uses {latest} GETs, oldest uses {oldest} GETs")


def lambda_sessions(endpoint):
    first, second = client_at(endpoint), client_at(endpoint)
    prefix = "lambda"
    revisions = wiki_s3.S3Store(BUCKET, prefix=prefix, client=first, may_update=can_edit_lambda)
    second_revisions = wiki_s3.S3Store(BUCKET, prefix=prefix, client=second, may_update=can_edit_lambda)
    sessions = wiki_s3_sessions.S3SessionStore(BUCKET, prefix=prefix, client=first)
    second_sessions = wiki_s3_sessions.S3SessionStore(BUCKET, prefix=prefix, client=second)
    seed_lambda(revisions)
    verify_lambda(revisions, sessions, second_revisions, second_sessions)
    verify_lambda_edits(revisions, sessions, second_revisions, second_sessions)
    digest = "d" * 64
    record = Session(wiki.AuthenticatedActor("manager", "fixture"), 123)
    sessions.create(digest, record)
    assert expect(ClientError, sessions.create, digest, record).response["ResponseMetadata"]["HTTPStatusCode"] == 412
    assert sessions.get(digest) == record
    sessions.delete(digest)
    assert sessions.get(digest) is None

    # MinIO uses fixture administrator credentials. Validate error classification
    # separately without claiming this exercises AWS IAM.
    with Stubber(first) as errors:
        errors.add_client_error("get_object", service_error_code="AccessDenied", http_status_code=403,
                                expected_params={"Bucket": BUCKET, "Key": f"lambda/moin-sessions-v1/{digest}"})
        assert expect(ClientError, sessions.get, digest).response["Error"]["Code"] == "AccessDenied"
    assert Path(wiki_s3_sessions.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    print("Installed Lambda v2 payload with two MinIO clients, shared S3 sessions and conditional edits passed")


if __name__ == "__main__":
    assert Path(wiki_s3.__file__).resolve().is_relative_to(sysconfig.get_path("purelib"))
    endpoint = sys.argv[1]
    client = client_at(endpoint)
    wait_until_ready(client)
    client.create_bucket(Bucket=BUCKET)
    revisions(endpoint)
    protected_reads(endpoint)
    rendered_fragments(endpoint)
    lambda_sessions(endpoint)
    race(endpoint)
    failed_publication(endpoint)
    lost_ack(endpoint)
    retry_and_reconcile(endpoint)
    history_read_cost(endpoint)
    print("Installed S3 adapter passed revision, protected reads, HTML, CAS race, orphan, retry, and lost acknowledgement checks")
