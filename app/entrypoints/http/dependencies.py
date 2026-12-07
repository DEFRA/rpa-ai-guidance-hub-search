"""What FastAPI hands the routes.

Only the HTTP entry point knows FastAPI. Each `get_*` here is a dependency that
a test can override by name, and each `Annotated` alias injects one into a
route or another dependency. The clients and services themselves are built by
the modules that own them, which take plain values.
"""

from typing import TYPE_CHECKING, Annotated

import fastapi

from app import config as app_config
from app.common import s3, sqs
from app.internal_guidance.index import active_index, chunk_index
from app.internal_guidance.ingestion import event_queue

if TYPE_CHECKING:
    import types_boto3_s3
    import types_boto3_sqs

Config = Annotated[app_config.AppConfig, fastapi.Depends(app_config.get_config)]
"""Injects the config into a FastAPI route or dependency."""


def get_s3_client(config: Config) -> types_boto3_s3.S3Client:
    return s3.get_s3_client(config)


S3 = Annotated["types_boto3_s3.S3Client", fastapi.Depends(get_s3_client)]
"""Injects the shared S3 client."""


def get_sqs_client(config: Config) -> types_boto3_sqs.SQSClient:
    return sqs.get_sqs_client(config)


SQS = Annotated["types_boto3_sqs.SQSClient", fastapi.Depends(get_sqs_client)]
"""Injects the shared SQS client."""


ChunkIndex = Annotated[
    chunk_index.ChunkIndex, fastapi.Depends(active_index.get_chunk_index)
]
"""Injects the index this replica has loaded."""


def get_indexing_queue(config: Config, client: SQS) -> event_queue.IndexingQueue:
    """The indexing queue the ingestion routes send to."""
    return event_queue.SqsIndexingQueue(client, config.search_indexing_sqs_queue_url)


IndexingQueue = Annotated[
    event_queue.IndexingQueue, fastapi.Depends(get_indexing_queue)
]
"""Injects the indexing queue into a FastAPI route."""
