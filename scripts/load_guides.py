#!/usr/bin/env python3
"""Load a directory of .docx guides into a local guidance hub, then index them.

    uv run --env-file .env task load-guides path/to/guides

Needs the dev stack running (`docker compose up` in rpa-ai-guidance-hub-dev).
The defaults are for running on the host. Inside the search container, where
only `app/` and `scripts/` are mounted, copy the guides in and point at the
services by their compose names:

    docker compose cp path/to/guides rpa-ai-guidance-hub-search:/tmp/guides
    docker compose exec rpa-ai-guidance-hub-search uv run task load-guides \\
        /tmp/guides --api-url http://rpa-ai-guidance-hub-api:8085 \\
        --uploader-url http://cdp-uploader:7337
Each .docx goes the same way a guide uploaded through the UI does:

1. upload: started at cdp-uploader, which scans it and delivers it to the
   source-docs bucket, then calls the API back
2. parse: the API parses it and records the title its minimal parse found
3. add: `POST /guides` with mocked criteria, the title being the parsed one
4. convert and publish: the API converts it to Markdown and stores the version

Then every version made is indexed, prepared then applied as `index-document`
does, one new active build per guide. The search service loads the active build at startup, so
restart it to serve them.

Each run uploads every file again, so a file loaded twice is two guides.
"""

import argparse
import asyncio
import dataclasses
import datetime as dt
import logging
import pathlib
import sys
import time
import uuid
from collections.abc import Awaitable, Callable, Sequence
from typing import Any

import httpx

from app import config as app_config
from app.common import mongo, s3
from app.internal_guidance.indexing import jobs
from app.internal_guidance.indexing.apply import document_applier
from app.internal_guidance.indexing.prepare import document_preparer
from app.internal_guidance.records import ids, models

logger = logging.getLogger("load_guides")

DOCX_TYPE = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

# The UI's limit on a guide's title.
MAX_TITLE_LENGTH = 200

# Every guide is for the one scheme year there is, as the UI sends it.
SCHEME_YEAR = 2026

POLL_INTERVAL_SECONDS = 1.0


class LoadError(Exception):
    """One guide could not be loaded."""


@dataclasses.dataclass(frozen=True)
class Endpoints:
    api: str
    uploader: str
    # How cdp-uploader, inside the compose network, reaches the API.
    callback: str
    source_docs_bucket: str


@dataclasses.dataclass(frozen=True)
class ReferenceData:
    """The labels each criterion can be given, from the API's reference data."""

    schemes: list[str]
    systems: list[str]
    audiences: list[str]
    guidance_types: list[str]


@dataclasses.dataclass(frozen=True)
class LoadedGuide:
    path: pathlib.Path
    title: str
    document_id: uuid.UUID
    version_id: uuid.UUID
    content_url: str


def main(argv: Sequence[str] | None = None) -> None:
    args = _parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")

    paths = sorted(args.directory.glob("*.docx"))
    # Word leaves `~$name.docx` lock files beside open documents.
    paths = [path for path in paths if not path.name.startswith("~$")]
    if not paths:
        sys.exit(f"No .docx files in {args.directory}")

    endpoints = Endpoints(
        api=args.api_url.rstrip("/"),
        uploader=args.uploader_url.rstrip("/"),
        callback=args.callback_url,
        source_docs_bucket=args.source_docs_bucket,
    )
    sys.exit(asyncio.run(_load_all(paths, endpoints, args.timeout)))


async def _load_all(
    paths: list[pathlib.Path], endpoints: Endpoints, timeout: float
) -> int:
    loaded: list[LoadedGuide] = []
    failed: list[pathlib.Path] = []

    async with httpx.AsyncClient(timeout=30) as client:
        reference = await _reference_data(client, endpoints.api)
        for position, path in enumerate(paths):
            try:
                guide = await _load(
                    client, endpoints, reference, path, position, timeout
                )
            except (LoadError, httpx.HTTPError) as error:
                logger.error("%s: %s", path.name, error)  # noqa: TRY400
                failed.append(path)
                continue
            logger.info("%s: published as %s", path.name, guide.document_id)
            loaded.append(guide)

    try:
        config = app_config.get_config()
        s3_client = s3.get_s3_client(config)
        preparer = document_preparer.from_config(config, s3_client)
        for guide in loaded:
            logger.info("%s: indexing", guide.path.name)
            apply_job = await preparer.prepare(_index_job(guide))
            await document_applier.publish_from_config(config, s3_client, apply_job)
    finally:
        if mongo.client is not None:
            await mongo.client.close()

    logger.info(
        "Loaded and indexed %d of %d guides. "
        "Restart the search service to serve the new index build.",
        len(loaded),
        len(paths),
    )
    for path in failed:
        logger.info("Failed: %s", path)
    return 1 if failed else 0


async def _load(
    client: httpx.AsyncClient,
    endpoints: Endpoints,
    reference: ReferenceData,
    path: pathlib.Path,
    position: int,
    timeout: float,
) -> LoadedGuide:
    upload_id, file_id = await _upload(client, endpoints, path, timeout)
    logger.info("%s: uploaded and scanned as file %s", path.name, file_id)

    staged = await _until(
        f"{path.name} to be parsed",
        timeout,
        lambda: _parsed(client, endpoints.api, file_id),
    )
    title = (staged.get("title") or path.stem).strip()[:MAX_TITLE_LENGTH]
    logger.info("%s: parsed, titled %r", path.name, title)

    document_id = await _add(
        client, endpoints.api, upload_id, file_id, path, title, reference, position
    )
    if document_id is None:
        saved = await _until(
            f"{path.name} to be converted",
            timeout,
            lambda: _saved(client, endpoints.api, file_id),
        )
        document_id = saved["documentId"]

    response = await client.get(f"{endpoints.api}/guides/{document_id}")
    response.raise_for_status()
    newest = max(response.json()["versions"], key=lambda version: version["createdAt"])
    return LoadedGuide(
        path=path,
        title=title,
        document_id=uuid.UUID(document_id),
        version_id=uuid.UUID(newest["id"]),
        content_url=newest["contentUrl"],
    )


async def _upload(
    client: httpx.AsyncClient,
    endpoints: Endpoints,
    path: pathlib.Path,
    timeout: float,
) -> tuple[str, str]:
    """Upload a file through cdp-uploader, as the UI's form does, and wait for its
    scan. Answers the upload's id and the file's."""
    response = await client.post(
        f"{endpoints.uploader}/initiate",
        json={
            "redirect": "/",
            "s3Bucket": endpoints.source_docs_bucket,
            "callback": endpoints.callback,
        },
    )
    response.raise_for_status()
    initiated = response.json()

    # `uploadUrl` is built for a browser from the uploader's APP_BASE_URL
    # (http://localhost:7337), so only its path is kept: inside the compose
    # network the uploader is somewhere else. Answered with a redirect to
    # `redirect`, which is not followed.
    upload_path = httpx.URL(initiated["uploadUrl"]).raw_path.decode()
    response = await client.post(
        f"{endpoints.uploader}{upload_path}",
        files={"file": (path.name, path.read_bytes(), DOCX_TYPE)},
        follow_redirects=False,
    )
    if response.status_code >= httpx.codes.BAD_REQUEST:
        response.raise_for_status()

    upload_id = initiated["uploadId"]
    file = await _until(
        f"{path.name} to be scanned",
        timeout,
        lambda: _scanned(client, endpoints.uploader, upload_id),
    )
    return upload_id, file["fileId"]


async def _scanned(
    client: httpx.AsyncClient, uploader: str, upload_id: str
) -> dict[str, Any] | None:
    response = await client.get(f"{uploader}/status/{upload_id}")
    response.raise_for_status()
    status = response.json()
    if status["uploadStatus"] != "ready":
        return None

    file = status.get("form", {}).get("file")
    if not isinstance(file, dict):
        msg = "cdp-uploader received no file"
        raise LoadError(msg)
    if file.get("fileStatus") != "complete":
        msg = f"rejected by cdp-uploader: {file.get('errorMessage')}"
        raise LoadError(msg)
    return file


async def _parsed(
    client: httpx.AsyncClient, api: str, file_id: str
) -> dict[str, Any] | None:
    staged = await _staged(client, api, file_id)
    if staged is None:
        # The callback has not reached the API yet.
        return None

    if staged["parsingStatus"] == "failed":
        msg = f"the API could not parse it: {staged.get('parsingError')}"
        raise LoadError(msg)
    return staged if staged["parsingStatus"] == "complete" else None


async def _saved(
    client: httpx.AsyncClient, api: str, file_id: str
) -> dict[str, Any] | None:
    staged = await _staged(client, api, file_id)
    if staged is None:
        msg = "the API's staging record has expired"
        raise LoadError(msg)

    if staged.get("savingStatus") == "failed":
        msg = f"the API could not convert it: {staged.get('saveError')}"
        raise LoadError(msg)
    return staged if staged.get("documentId") and staged.get("promotedAt") else None


async def _staged(
    client: httpx.AsyncClient, api: str, file_id: str
) -> dict[str, Any] | None:
    response = await client.get(f"{api}/guides/staging/{file_id}")
    if response.status_code == httpx.codes.NOT_FOUND:
        return None
    response.raise_for_status()
    staged: dict[str, Any] = response.json()
    return staged


async def _add(
    client: httpx.AsyncClient,
    api: str,
    upload_id: str,
    file_id: str,
    path: pathlib.Path,
    title: str,
    reference: ReferenceData,
    position: int,
) -> str | None:
    """Add the guide with mocked criteria, which starts its conversion.

    Answers its document id if the API had converted this upload already.
    """
    response = await client.post(
        f"{api}/guides",
        json={
            "source": {"uploadId": upload_id, "fileId": file_id, "filename": path.name},
            "metadata": _mocked_criteria(title, reference, position),
            "versionNumber": "1.0",
            "createdBy": {"id": "load-guides", "displayName": "Load guides script"},
        },
    )
    response.raise_for_status()
    if response.status_code == httpx.codes.OK:
        document_id: str = response.json()["id"]
        return document_id
    return None


def _mocked_criteria(
    title: str, reference: ReferenceData, position: int
) -> dict[str, Any]:
    """The answers the UI's journey collects, made up.

    Each criterion takes the next of its reference values in turn, so a directory
    of guides spreads across every filter.
    """

    def nth(labels: list[str]) -> list[str]:
        return [labels[position % len(labels)]] if labels else []

    return {
        "guideTitle": title,
        "schemes": nth(reference.schemes),
        "schemeYear": SCHEME_YEAR,
        "owner": "Guidance team",
        "goal": f"Mocked purpose for {title}.",
        "requirements": "None.",
        "systems": nth(reference.systems),
        "audience": nth(reference.audiences),
        "guidanceType": nth(reference.guidance_types),
    }


async def _reference_data(client: httpx.AsyncClient, api: str) -> ReferenceData:
    async def labels(name: str) -> list[str]:
        response = await client.get(f"{api}/reference/{name}")
        response.raise_for_status()
        return [option["label"] for option in response.json()]

    return ReferenceData(
        schemes=await labels("schemes"),
        systems=await labels("systems"),
        audiences=await labels("audiences"),
        guidance_types=await labels("guidance-types"),
    )


async def _until[T](
    waiting_for: str,
    timeout: float,
    check: Callable[[], Awaitable[T | None]],
) -> T:
    """Call `check` until it answers something other than None."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        answer = await check()
        if answer is not None:
            return answer
        await asyncio.sleep(POLL_INTERVAL_SECONDS)

    msg = f"gave up after {timeout:.0f}s waiting for {waiting_for}"
    raise LoadError(msg)


def _index_job(guide: LoadedGuide) -> jobs.IndexJob:
    return jobs.IndexJob(
        source_type=models.SourceType.GUIDE,
        document_id=ids.DocumentId(guide.document_id),
        version_id=ids.VersionId(guide.version_id),
        status=models.DocumentStatus.PUBLISHED,
        content_url=guide.content_url,
        occurred_at=dt.datetime.now(dt.UTC),
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Upload, convert and index a directory of .docx guides."
    )
    parser.add_argument("directory", type=pathlib.Path)
    parser.add_argument("--api-url", default="http://localhost:8085")
    parser.add_argument("--uploader-url", default="http://localhost:7337")
    parser.add_argument(
        "--callback-url",
        default="http://rpa-ai-guidance-hub-api:8085/guides/staging/callback",
        help="Where cdp-uploader calls the API back, from inside the compose network",
    )
    parser.add_argument(
        "--source-docs-bucket", default="rpa-ai-guidance-hub-source-docs"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=180,
        help="Seconds to wait for each of scanning, parsing and converting",
    )
    return parser


if __name__ == "__main__":
    main(sys.argv[1:])
