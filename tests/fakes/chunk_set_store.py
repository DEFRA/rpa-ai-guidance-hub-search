"""In-memory `ChunkSetStore`."""

from app.internal_guidance.records import chunk_sets, ids, models


class InMemoryChunkSetStore:
    def __init__(self) -> None:
        self.sets: dict[str, chunk_sets.ChunkSet] = {}

    async def put(self, chunk_set: chunk_sets.ChunkSet) -> str:
        self.sets[chunk_set.key] = chunk_set
        return chunk_set.key

    async def get(self, key: str) -> chunk_sets.ChunkSet | None:
        return self.sets.get(key)

    async def delete(
        self,
        strategy: str,
        document_id: ids.DocumentId,
        version_id: ids.VersionId,
    ) -> None:
        for status in models.DocumentStatus:
            self.sets.pop(
                chunk_sets.key(strategy, document_id, version_id, status), None
            )
