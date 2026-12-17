# rpa-ai-guidance-hub-search

This is work-in-progress. See [To Do List](./TODO.md)

- [rpa-ai-guidance-hub-search](#rpa-ai-guidance-hub-search)
  - [Requirements](#requirements)
    - [Python](#python)
    - [Environment Variable Configuration](#environment-variable-configuration)
    - [Linting and Formatting](#linting-and-formatting)
    - [Docker](#docker)
  - [Local development](#local-development)
    - [Setup & Configuration](#setup--configuration)
    - [Development](#development)
    - [Testing](#testing)
    - [Production Mode](#production-mode)
  - [Where code goes](#where-code-goes)
    - [Domains](#domains)
    - [Schemas and models](#schemas-and-models)
    - [Ids](#ids)
    - [Guarding routes](#guarding-routes)
  - [Authentication](#authentication)
  - [API endpoints](#api-endpoints)
  - [The indexing queue's events](#the-indexing-queues-events)
  - [Custom Cloudwatch Metrics](#custom-cloudwatch-metrics)
  - [Pipelines](#pipelines)
    - [Dependabot](#dependabot)
    - [SonarCloud](#sonarcloud)
  - [Licence](#licence)
    - [About the licence](#about-the-licence)

## Requirements

### Python

Please install python `>= 3.14` (see `.python-version`) and `pipx` in your environment. This project uses [uv](https://github.com/astral-sh/uv) to manage the environment and dependencies.

```python
# install uv via pipx
pipx install uv

# sync dependencies
uv sync

# source python venv
source .venv/bin/activate

# install the pre-commit hooks
pre-commit install
```

This opinionated template uses the [`Fast API`](https://fastapi.tiangolo.com/) Python API framework.

### Environment Variable Configuration

The application uses Pydantic's `BaseSettings` for configuration management in `app/config.py`, automatically mapping environment variables to configuration fields. Configuration is loaded using `python-dotenv` which supports both `.env` files and environment variables.

In CDP, environment variables and secrets need to be set using CDP conventions. See links below:
- [CDP App Config](https://github.com/DEFRA/cdp-documentation/blob/main/how-to/config.md)
- [CDP Secrets](https://github.com/DEFRA/cdp-documentation/blob/main/how-to/secrets.md)

For local development - see [instructions below](#local-development).

#### Ingestion Configuration

| Variable | Description | Default |
| --- | --- | --- |
| `INGESTION_MODE` | `http` mounts the [ingestion routes](#api-endpoints) for the CMS to push document versions to; `s3` leaves them out. The queue consumers and the `index-guide` script work in both. | `http` |
| `INDEX_REFRESH_INTERVAL_SECONDS` | How often each replica checks MongoDB for a newer active index build and swaps it in. | `60` |
| `SEARCH_INDEXING_SQS_QUEUE_URL` | The indexing queue: guide events to prepare (CloudEvents; see [Indexing](#indexing)). Standard. | required |
| `SEARCH_INDEX_SYNC_SQS_QUEUE_URL` | The index sync queue: jobs for the index's single writer. Must be FIFO. | required |
| `SQS_SHUTDOWN_TIMEOUT_SECONDS` | How long the queue consumers wait for messages in flight on shutdown; uvicorn waits 5 seconds longer. | `20` |
| `MANAGED_DOCS_S3_BUCKET` | The only bucket a version's `contentUrl` may name; the API writes each version's `content.md` there. | `rpa-ai-guidance-hub-managed-docs` |
| `SEARCH_STORE_S3_BUCKET` | Where sections, staged chunk sets and index builds are kept | `rpa-ai-guidance-hub-search-store` |

#### Authentication Configuration

| Variable | Required | Description | Default |
| --- | --- | --- | --- |
| `AWS_ACCOUNT` | with `USE_AUTH` (set by CDP) | 12-digit AWS account ID. Forms the caller role ARNs, see [Authentication](#authentication) | |
| `USE_AUTH` | no | Require a CDP web-identity token on API routes, see [Authentication](#authentication) | `false` |
| `CDP_JWT_ISSUER` | with `USE_AUTH` (set by CDP) | Expected token issuer (`iss`) | |
| `CDP_JWT_JWKS_URI` | with `USE_AUTH` (set by CDP) | URL of the issuer's JWKS, used to verify token signatures | |

`AWS_ACCOUNT`, `CDP_JWT_ISSUER` and `CDP_JWT_JWKS_URI` are injected automatically by the CDP
platform, so they are never set in a deployed environment's config. They only need to be in `.env`
for local runs.

### Linting and Formatting

This project uses [Ruff](https://github.com/astral-sh/ruff) for linting and formatting Python code.

#### Running Ruff

To run Ruff from the command line:

```bash
# Run linting with auto-fix
uv run ruff check . --fix

# Run formatting
uv run ruff format .
```

#### Pre-commit Hooks

This project uses [pre-commit](https://pre-commit.com/) to run linting and formatting checks automatically before each commit.

The pre-commit configuration is defined in `.pre-commit-config.yaml`

To set up pre-commit hooks:

```bash
# Set up the git hooks
pre-commit install
```

To run the hooks manually on all files:

```bash
pre-commit run --all-files
```

#### VS Code Configuration

For the best development experience, configure VS Code to use Ruff:

1. Install the [Ruff extension](https://marketplace.visualstudio.com/items?itemName=charliermarsh.ruff) for VS Code
2. Configure your VS Code settings (`.vscode/settings.json`):

```json
{
    "editor.formatOnSave": true,
    "editor.codeActionsOnSave": {
        "source.fixAll.ruff": "explicit",
        "source.organizeImports.ruff": "explicit"
    },
    "ruff.lint.run": "onSave",
    "[python]": {
        "editor.defaultFormatter": "charliermarsh.ruff",
        "editor.formatOnSave": true,
        "editor.codeActionsOnSave": {
            "source.fixAll.ruff": "explicit",
            "source.organizeImports.ruff": "explicit"
        }
    }
}
```

This configuration will:

- Format your code with Ruff when you save a file
- Fix linting issues automatically when possible
- Organize imports according to isort rules

#### Ruff Configuration

Ruff is configured in the `.ruff.toml` file

### Docker

This repository uses Docker throughput its lifecycle i.e. both for local development and the environments. A benefit of this is that environment variables & secrets are managed consistently throughout the lifecycle

See the `Dockerfile` and `compose.yml` for details

## Local development

### Setup & Configuration

Follow the convention below for environment variables and secrets in local development.

**Environment variables:** `.env` file in the project root.

**Compose directory:** The `compose/` directory contains helper scripts and environment configurations:
- `compose/floci/start.d/10-setup-resources.sh` - This script is used to set up the necessary AWS resources in the local Floci environment. It runs when the Floci container starts, ensuring that your local AWS environment is ready for development.

**Libraries:** Ensure the python virtual environment is configured and libraries are installed using `uv sync`, [as above](#python)

**Pre-Commit Hooks:** Ensure you install the pre-commit hooks, as above

### Development

This app can be run locally by either using the Docker Compose project or project scripts.

#### Using Docker Compose

To run the application using Docker Compose, you can use the following command:

```bash
docker compose up --build
```

If you want to enable hot-reloading, you can press the `w` key once the compose project is running to enable `watch` mode.

#### Running on the host

To run the application directly on the host with its dependencies in Docker:

```bash
# start the dependencies only
docker compose up -d floci mongodb redis

# start the application
uv run --env-file .env rpa-ai-guidance-hub-search
```

This loads configuration from `.env`, and enables hot-reload when `PYTHON_ENV=development`.

The service will then run on `http://localhost:8085`

#### Sending it a document

With the service running, send it a guide version the way the CMS will. The
reply is `202` once the request is queued; the outcome is in the service's log.
The content must already be in the managed-docs bucket.

```bash
# content the API has stored in S3
aws --endpoint-url http://localhost:4566 s3 cp guide.md \
    s3://rpa-ai-guidance-hub-managed-docs/<doc>/<ver>/content.md
uv run task send-guide --document-id <uuid7> --version-id <uuid7> \
    --title "Claims Guidance" \
    --content-url s3://rpa-ai-guidance-hub-managed-docs/<doc>/<ver>/content.md

# remove the version
uv run task send-guide --document-id <uuid7> --version-id <uuid7> --delete
```

See [`scripts/README.md`](scripts/README.md) for `index-guide`, which indexes a
version from S3 without the HTTP routes.

### Testing

Ensure the python virtual environment is configured and libraries are installed using `uv sync`, [as above](#python)

Testing follows the [FastApi documented approach](https://fastapi.tiangolo.com/tutorial/testing/); using pytest & starlette.

To test the application run:

```bash
uv run pytest
```

#### Auth tests

`tests/entrypoints/http/auth/` exercises the real authentication flow offline: a request goes through
`PyJWKClient`, signature and claim checks, and the caller check, and the test asserts the response
and the log lines. Nothing touches the network.

- The issuer's JWKS endpoint (a fake `https://fake-issuer.invalid/...` URL) is played back by
  [vcrpy](https://vcrpy.readthedocs.io/) from the cassettes in `tests/entrypoints/http/auth/cassettes/`
  (`record_mode="none"`, so any unexpected request fails the test). Nothing was recorded: the cassettes are generated.
- The keys in `tests/entrypoints/http/auth/keys/` are **fake**, throwaway keys: they are labelled as such, protect
  nothing, and must never be used anywhere real. They sign the test tokens (`jwks.token("expired")`,
  `jwks.token("forged_signature")` ...; see `tests/entrypoints/http/auth/jwks.py`), and the cassettes serve their public
  halves.
- Both are written by `scripts/generate_auth_fixtures.py`; never edit them by hand. `uv run task auth-fixtures`
  rebuilds the cassettes from the keys, and `uv run task auth-fixtures --new-keys` makes new keys first.
  `tests/unit/scripts/test_generate_auth_fixtures.py` fails if the cassettes are stale.
- Guards are tested at every level they can be applied: app, router, `include_router`, route and
  handler parameter, plus stacked guards and the real app's wiring.

## Where code goes

### Domains

Each document type is a domain package with its own logical index, its own
pipeline and its own routes, built on shared code that never imports a domain.
Internal guidance (the CMS's guides, index `internal-guidance`) is the only one
today, in `app/internal_guidance/`. A new type (GOV.UK content next) is a
sibling package; code moves into shared code only once two domains need it.
Inside `internal_guidance/` code may say "guide"; shared code says "document".

```text
entrypoints/http (FastAPI)     entrypoints/queue_consumers (SQS)     scripts/
           \                              |                            /
            internal_guidance/ingestion: guide events -> prepare -> index sync queue
                                          |
   intake -> indexing/prepare -> (index sync queue) -> indexing/apply      search (read)
                    \                                        |              /
                     records                       index (fields, Tantivy, builds)

shared:  common (clients, CloudEvents, SQS consumer, tracing, metrics)   matching
```

```text
prepare:  source reader -> SourceDocument -> sectioning -> SectionRecord (stored)
                                                               |
                         chunking strategy -> ChunkSet (staged) -> ApplyJob
apply:    ApplyJob -> staged ChunkSet -> index build (published)
```

Inside `app/internal_guidance/`:

- **`records/`** is the canonical, source-neutral model: a
  `DocumentHeader` per version (with the `url` a reader views it at, and
  `source`, what the CMS says about the guide, `source_metadata.GuideMetadata`),
  `SectionRecord`s (whole sections, kept as blocks, with a section
  `content_hash`) and the `ChunkRecord`s a strategy derives from them. Sections
  are stored as `sections/{documentId}/{versionId}.jsonl`, and are what every
  rebuild starts from. A `ChunkSet` is one strategy's chunks of one version at
  one status, staged as `staged/{strategy}/{documentId}/{versionId}/{status}.jsonl`
  for the apply step.
- **Ids**: every document and version id is a UUID: the CMS's, always UUIDv7.
  A future document type without UUIDs of its own mints them in its own
  domain.
- **`ingestion/`** is how guide versions arrive: the indexing queue's guide
  events (`models.py`) that the HTTP routes (`entrypoints/http/v1/ingestion/`)
  send (`event_queue.py`), and the preparation that handles each
  (`preparation.py`, see [Indexing](#indexing)). It is the one place in the
  domain that puts the steps together.
- **`intake/`** reads the CMS's guides: `guide_content` fetches a version's
  `content.md`, `guide_markdown` parses it, `guide_source` makes the
  `SourceDocument`, and `guide_cms` models the CMS API's guide and its
  metadata. It never touches the index.
- **`indexing/`** indexes a version in two steps (`stages.py`), so that
  preparing scales out while a single writer applies. `models.py` holds the
  index sync queue's events, and `index_sync.py` sends them:
  - **`prepare/`** turns an `IndexJob` into an `ApplyJob`. A `SourceReader` per
    source type (`intake.guide_source` today) reads one version into a
    `SourceDocument`, `sectioning` makes the canonical sections, and a named
    `ChunkingStrategy` (`packed-800-v4` for the keyword index) chunks them.
    `DocumentPreparer` stores the sections and stages the chunk set. It never
    touches the index.
  - **`apply/`** writes an `ApplyJob`'s staged chunk set to the index.
    `DocumentApplier` refuses chunks from any strategy but
    `index_schema.CHUNK_STRATEGY`, and `publish` applies a job to the active
    build and publishes the result; `index_writer` is the single writer that
    publishes each batch from the index sync queue. It never reads a source or
    chunks.
- **`search/`** answers queries from the index.
  `app/entrypoints/http/v1/` is the HTTP contract; a breaking change is a
  new `http/v2/` beside it.
- **`index/`** is the index itself: its fields and `SCHEMA_VERSION`, the
  `ChunkIndex` protocols, the Tantivy engine, and its builds in S3 and the
  active build in MongoDB, both keyed by schema version. Each replica checks
  the active build every `INDEX_REFRESH_INTERVAL_SECONDS` (default 60) and
  swaps in a newer one.

Shared, and never importing a domain:

- **`app/common/`** holds the clients (Mongo, S3, SQS), CloudEvents, the SQS
  consumer, tracing, metrics and TLS.
- **`app/matching/`** decides what counts as a match, for the engine and for
  excerpts alike.

And the entry points, which no domain imports:

- **`app/entrypoints/`** runs the app: FastAPI (`fastapi.py`, with the routes,
  their schemas and dependencies in `http/`, the only code that knows FastAPI)
  and the queue consumers (`queue_consumers.py`), which hand each message's
  event to its sub-domain. A queue is an entry point, not a domain.

Within the domain, the write side (`intake`, `indexing`) and the read side
(`search`) never import each other, preparing never imports the index or
applying, applying never imports preparing or intake, and `records` imports
nothing above it. `tests/test_import_boundaries.py` enforces all of this.

### Schemas and models

Each layer knows only the one directly below it:

```text
HTTP JSON  <-  schemas.py   Pydantic: from_model() and conversions to models
                   |
               models.py    dataclasses and enums: to_document() / from_document()
                   |
               Mongo record (a dict)
```

- **`schemas.py`** holds the shapes that cross the HTTP boundary: request bodies,
  response bodies, and payloads other services send us (such as cdp-uploader's
  callback). They are Pydantic, which validates them, writes them into the OpenAPI
  document and spells them in camelCase on the wire. A schema converts to and from
  models, and knows nothing of how anything is stored.
- **`models.py`** holds what the service works with: plain dataclasses and enums,
  with no HTTP in them. A model converts itself to and from the record Mongo stores
  (`to_document()` and `from_document()`), so the stored field names are written
  down once. A model never imports a schema.
- **Routers** only call the conversions; they don't build shapes themselves.
- The role decides the file, not the library: `AppConfig` is Pydantic and lives in
  `config.py`.

### Ids

`app/internal_guidance/records/ids.py` gives each kind of id a type of its own (`typing.NewType`), so
mypy refuses one where another belongs:

- **`DocumentId` and `VersionId`** are uuids. A guide's are the CMS's, always
  version 7 (time-ordered), and refused otherwise: a path id that isn't one is
  answered with 422.
- **`SectionId` and `ChunkId`** are `str`, hashed from what they identify unless
  the source supplies its own.

### Guarding routes

Routes are guarded by a FastAPI dependency from `app/entrypoints/http/auth/service.py`, and the guard can go at any level:

```python
from app.entrypoints.http.auth import callers, service

app = fastapi.FastAPI(
    dependencies=[fastapi.Depends(service.allow_all_known())]
)  # whole app
router = fastapi.APIRouter(
    dependencies=[fastapi.Depends(service.allow_all_known())]
)  # one router


@router.get(
    "/thing",
    dependencies=[fastapi.Depends(service.allow(callers.KnownCallers.GUIDANCE_HUB_UI))],
)
async def thing() -> None: ...  # one route
```

- `allow_all_known()` admits every caller in `KnownCallers`; `allow(*names)` admits only those named.
  Stacking guards is safe: the most restrictive one wins.
- To add a caller, add it to `KnownCallers` in `app/entrypoints/http/auth/callers.py`. Names are checked when the route
  is declared, so a typo fails at import instead of returning 403s.
- As built, `create_app` in `app/entrypoints/fastapi.py` puts one guard on a router that holds every
  route except `/health`. The guard checks `USE_AUTH` per request, from the injected config.
  A new router should be included there, or guarded itself.
  `tests/entrypoints/http/auth/test_jwks_integration.py` fails if any documented operation answers a tokenless request
  with something other than 401.

## Authentication

The search service can require callers to present a CDP web-identity token. It is **off by default**
(`USE_AUTH=false`) so local development needs nothing; turn it on with `USE_AUTH=true` plus
`AWS_ACCOUNT`, `CDP_JWT_ISSUER` and `CDP_JWT_JWKS_URI` (CDP supplies all three in a deployed environment; set them in `.env` locally). When on, every route except `/health` and the generated
docs (`/docs`, `/redoc`, `/openapi.json`) needs one.

**What a caller sends:** `Authorization: Bearer <jwt>`.

**What the service checks, in order:**

1. The header is a bearer token.
2. The token's `kid` matches a key in the issuer's JWKS (fetched from `CDP_JWT_JWKS_URI` and cached;
   PyJWT refreshes it when it sees an unknown `kid`, at most once per cooldown).
3. The signature is valid, the algorithm is `RS256`, `iss` equals `CDP_JWT_ISSUER`, `aud` is
   `rpa_ai_guidance_hub_search`, and `exp` is present and in the future (`nbf`, if present, has passed).
4. The `sub` is a role ARN of the form `arn:aws:iam::<AWS_ACCOUNT>:role/<name>` where `<name>` is a
   known caller (currently `rpa-ai-guidance-hub-api` and `rpa-ai-guidance-hub-ui`), and that caller is allowed on the route.

**Responses.** They are deliberately generic, so a caller cannot probe which check failed; the
specific reason is only in the logs (from the `app.entrypoints.http.auth.service` logger).

| Status | Detail | Meaning |
| --- | --- | --- |
| 401 | `Missing or malformed bearer token` | No header, wrong scheme, or empty token |
| 401 | `Token has expired` | `exp` has passed |
| 401 | `Invalid token` | Not a JWT, or no matching signing key |
| 403 | `Invalid token` | Bad signature, issuer, audience, algorithm, or a missing/immature claim |
| 403 | `Forbidden` | Valid token, but the subject is not a known caller, or the caller is not allowed on this route |
| 503 | `Unable to verify token at this time` | The JWKS endpoint is unreachable or returned something unusable |

Tokens are never logged, and neither are exceptions' tracebacks for auth failures.

## API endpoints

| Endpoint                        | Description                    |
|:--------------------------------| :----------------------------- |
| `GET: /docs`                    | Automatic API Swagger docs (the same document is committed as `docs/openapi.json`; regenerate with `uv run task openapi`) |
| `GET: /health`                  | Health check endpoint          |
| `GET: /v1/search`               | Word search (`q`, optionally inside one document with `tag`, paged by `limit` and `offset`; `group=document` pages documents instead, each with its best `sections`) or title search (`title`); published documents only for now |
| `PUT: /documents/{documentId}/versions/{versionId}` | Queue a version to be indexed (202). The body carries `contentUrl` (`s3://<managed-docs bucket>/…/content.md`), `status`, `occurredAt`, `versionNumber` and the CMS `metadata`. Inline `content` is refused (422): a whole document can be larger than a queue message. `status` must be `published` (the index holds one version per document, so anything else is refused with 422), and `metadata.guideTitle` is required: it is the indexed title, never the Markdown's `# ` line. A version older than the one indexed is skipped. 503 if the request could not be queued. `http` mode only. |
| `DELETE: /documents/{documentId}/versions/{versionId}` | Queue a version's removal at every status (202): from the index if it is the version indexed, and its staged files. 503 if it could not be queued. `http` mode only. |
| `GET: /v1/internal-guidance/search` | `GET /v1/search` with OpenSearch's names: `documentId` for `tag`, `collapse=documentId` for `group=document`, `size` and `from` for `limit` and `offset`. Same responses. |
| `GET: /v1/internal-guidance/docs/{documentId}/matches` | Every place the words (`q`) are in the document's indexed version, as `GET /v1/documents/{documentId}/matches` |
| `PUT: /v1/internal-guidance/docs/{documentId}` | `PUT /documents/{documentId}/versions/{versionId}` with the version in the body (`versionId`). `http` mode only. |
| `DELETE: /v1/internal-guidance/docs/{documentId}?versionId=` | `DELETE /documents/{documentId}/versions/{versionId}` with the version in the query. `http` mode only. |

All routes except `/health` and the generated docs require a token when `USE_AUTH=true`, see
[Authentication](#authentication).

Each index type gets routes of its own under `/v1/{index}` (`internal-guidance` today), named after OpenSearch's where they can be. The routes above them stay as they are for the callers that use them; both answer from the same code, and the newer ones' tests check that they answer the same.

## Indexing

Indexing runs through two SQS queues, so any number of replicas prepare while
only one writes to the index. Each queue belongs to the sub-domain it reaches,
whose `models.py` defines its events; the consumers are entry points
(`app/entrypoints/queue_consumers.py`), like the HTTP routes.

1. **Ingestion routes → indexing queue** (`app/internal_guidance/ingestion/`). Each route puts a
   guide event on the indexing queue and replies 202. `rpa-ai-guidance-hub-api`
   will publish the same events to its guide-events topic, which is subscribed
   to the same queue.
2. **Preparation** (`app/internal_guidance/ingestion/preparation.py`, every replica, up to 4
   messages at once). It reads the version's `content.md` from the managed-docs
   bucket, stores its sections, and stages its chunks as one object in the
   search-store bucket (`staged/{strategy}/{documentId}/{versionId}/{status}.jsonl`,
   written in one PUT, so it is whole or absent). Then it puts an event naming
   that object on the index sync queue. A deletion is forwarded as a removal.
3. **Index sync queue (FIFO)** (`app/internal_guidance/indexing/`). Every event is in one message
   group, so SQS hands them to one receiver at a time across all replicas. Each
   is deduplicated by its event's `id`, which is derived from what the event says,
   so a retried preparation sends one event.
4. **Index writer** (`app/internal_guidance/indexing/apply/index_writer.py`, one receiver at a
   time, up to 10 messages). It publishes the batch's jobs to the index in one
   publish, then deletes each removed version's sections and staged chunk set.
   Only the messages that fail are left to be retried; the rest are
   acknowledged. Their order doesn't matter, because the applier refuses a
   version older than one it has seen, or one that was removed, without reading
   its staged chunks. The queue is FIFO for its single receiver, not its order.

A message whose handler fails is retried after its visibility timeout, and moved
to the queue's `-deadletter` queue after 3 receives: content that is missing or
may not be read, a malformed event, or a `contentUrl` outside the managed-docs
bucket. Every step is idempotent, so redriving a dead letter is always safe.
Failures are logged and counted (`IngestionFailed`, with `ENABLE_METRICS`).

### Events

Every message on both queues is a [CloudEvents 1.0](https://github.com/cloudevents/spec/blob/v1.0.2/cloudevents/spec.md)
event in structured JSON mode: the whole event is the message body. All of them
subclass the one CloudEvents base in `app/common/cloudevents.py`. The contract is
the AsyncAPI 3.0 document [`docs/asyncapi.yaml`](docs/asyncapi.yaml): both queues,
their SQS bindings, every message with an example, and their payload schemas,
generated from the models (`uv run task asyncapi`). The pull-request workflow
checks it is current and valid.

| Queue | `type` | `data` |
| --- | --- | --- |
| indexing | `uk.gov.defra.rpa.guidancehub.guide.version.published` | `documentId`, `versionId`, `sourceType`, `status`, `contentUrl`, `versionNumber`, `metadata` (the PUT body's keys) |
| indexing | `uk.gov.defra.rpa.guidancehub.guide.version.deleted` | `documentId`, `versionId` |
| index sync | `uk.gov.defra.rpa.guidancehub.search.guide.version.prepared` | `documentId`, `versionId`, `status`, `strategy`, `chunkSet` (`bucket`, `key`) |
| index sync | `uk.gov.defra.rpa.guidancehub.search.guide.version.removal-requested` | `documentId`, `versionId` |

- Guide events are the hub's, not search's: the API will produce them, and
  search's routes send them only until it does. So `source` names whichever
  service sent one and is never checked (today always
  `/rpa-ai-guidance-hub-search/ingestion`), and their `type`s and `dataschema`s
  name the hub. The index sync queue's events are search's own.
- `dataschema` is a URN naming the `data` schema's owner, the schema and its
  major version (`urn:defra:rpa-ai-guidance-hub:events:guide-version-published:v1`);
  the AsyncAPI document gives each schema its URN as `$id`.
- `time` is when the version reached its status (the PUT body's `occurredAt`).
- `subject` is `documents/{documentId}/versions/{versionId}`.
- The `cdprequestid` extension carries the CDP trace id, so the writer's logs
  carry the id of the request that started the work.

Within v1, changes are additive and readers ignore what they don't know. A
breaking change to `data` is a new schema and URN (`…:v2`), with the same `type`.
On the indexing queue, an event of another type is acknowledged and ignored,
since the topic may carry guide events search doesn't need; on the index sync
queue, which only search writes, it is dead-lettered. An event of a known type
that doesn't validate, or names a schema version the service doesn't read, is
dead-lettered.

If the topic's subscription doesn't use raw message delivery, guide events
arrive inside an SNS envelope; setting the consumer's `unwrap_sns=True` reads
both forms.

## Custom Cloudwatch Metrics

`app/common/metrics.py` sends metrics in the Embedded Metric Format (EMF) through the
[aws embedded metrics library](https://github.com/awslabs/aws-embedded-metrics-python),
with the same calls as the UI's `@defra/cdp-metrics`: `counter`, `millis`, `gauge` and
`timer`. A call never raises or waits: it queues its metric and returns, as the UI does,
and a thread of the helper's own sends each to the CloudWatch agent sidecar. If the
agent stops reading, up to 1,000 metrics wait, and any more are dropped, with a warning
at most once a minute.
Once the queue consumers have stopped, the lifespan gives queued metrics up to 2 seconds
to be sent (`metrics.drain`); any left after that are lost, with a warning, so a stuck
agent cannot hold up shutdown.

`create_app` turns sending on or off from `ENABLE_METRICS` (`metrics.configure`); when
it is off, every call does nothing, so callers never check. Where metrics go is set by
the library's `AWS_EMF_*` variables, which CDP sets; `AWS_EMF_ENVIRONMENT=local` writes
them to stdout.

Each metric is named for what it measures, as CDP's metrics guide expects: a dashboard
picks a metric by name, and its dimensions are optional detail. Nothing in a route or
handler knows about metrics: the routes' dependencies hand them a timed search service
and match finder (`entrypoints/http/search_metrics`), and the queue consumers wrap their
handlers (`queue_consumers.measured_handle`, `measured_publish`, `hooks`). To time or
count something else, add a metric named for it.

| Metric | Unit | Dimensions | When |
|---|---|---|---|
| `SearchDuration` | Milliseconds | `Kind`; and none | Time to answer each search, sent by kind and across kinds (percentiles of separate series can't be combined); a search with too many matches, or of a document with nothing indexed, is not timed |
| `PrepareDuration` | Milliseconds | none | Time to prepare a published version, until its job is on the index sync queue; a removal is not timed |
| `IndexPublishDuration` | Milliseconds | none | Time for the index writer to publish each batch |
| `IndexPublishBatchSize` | None | none | Jobs in each batch |
| `MessageFailed` | Count | `Queue` | Messages whose handling failed |

| Dimension | Values | Meaning |
|---|---|---|
| `Kind` | `words`, `documents`, `titles`, `matches` | Which search was made |
| `Queue` | `indexing`, `index_sync` | The queue a message came from |

Keep each dimension's values few: never a term, user, document or version id. Usage
(how many searches, and how many find nothing) is the UI's to count, and a duration's
sample count gives the rate.

## Logs

In CDP, logs are written as ECS JSON (`logging.json`), and CDP's log pipeline keeps only
an allowlisted set of fields: any other field on a line is dropped before OpenSearch.
So a log call puts what an investigator needs in its message, as `%s` arguments, and
names what happened with `extra=log_events.event(...)` (or `log_events.failure`). That
gives `event.action` (e.g. `version_applied`) and `event.outcome`, plus `event.reference`
(the id the line is about) and `event.reason` when given. All four are kept, so lines
can be grouped and counted by `event.action` whatever their message.
`tests/unit/common/test_log_events.py` checks these fields against CDP's allowlist, and
that every log call in `app/` takes its `extra` from `log_events`. Never log what a person
typed.

`@defra/cdp-log-pipeline` shows what CDP would keep of a line; the dev orchestrator's
`logs` profile runs it over every container.

## Pipelines

### Dependabot

We have added an example dependabot configuration file to the repository. You can enable it by renaming
the [.github/example.dependabot.yml](.github/example.dependabot.yml) to `.github/dependabot.yml`

### SonarCloud

Instructions for setting up SonarCloud can be found in [sonar-project.properties](./sonar-project.properties)

## Licence

THIS INFORMATION IS LICENSED UNDER THE CONDITIONS OF THE OPEN GOVERNMENT LICENCE found at:

<http://www.nationalarchives.gov.uk/doc/open-government-licence/version/3>

The following attribution statement MUST be cited in your products and applications when using this information.

> Contains public sector information licensed under the Open Government license v3

### About the licence

The Open Government Licence (OGL) was developed by the Controller of Her Majesty's Stationery Office (HMSO) to enable
information providers in the public sector to license the use and re-use of their information under a common open
licence.

It is designed to encourage use and re-use of information freely and flexibly, with only a few conditions.
