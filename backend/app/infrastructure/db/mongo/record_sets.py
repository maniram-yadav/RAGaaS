"""Replaces all records of a kind that belong to a document, atomically.

Column profiles and table rows are replaced as a whole. In Postgres that is one
transaction. MongoDB only has transactions on a replica set, which the local
setup isn't, but changing a single document is always atomic. So the document
lists its sets of records in `record_sets`:

    {"collection": str, "name": str | None, "run": UUID, "state": str}

Every replacement is a run. It writes its records under a new run id, where
nobody reads them, and then makes itself `current` in one update of the
document, which also checks that the document isn't being deleted. The records
of the runs it replaced become `obsolete` and are deleted.

A run that was cut off (a killed worker) leaves an entry behind, so the next
replacement of the same set, or deleting the document, removes its records.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from typing import Any, TypeVar
from uuid import UUID, uuid4

from pymongo import ReturnDocument
from pymongo.errors import PyMongoError

from app.domain.ingestion.entities import DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.infrastructure.db.mongo.connection import DOCUMENTS, MongoConnection

logger = logging.getLogger(__name__)

T = TypeVar("T")

_WRITING = "writing"
_CURRENT = "current"
_OBSOLETE = "obsolete"


class RecordSets:
    """The sets of records that documents have in one collection."""

    def __init__(self, connection: MongoConnection, collection: str) -> None:
        self._connection = connection
        self._collection = collection

    async def replace(
        self,
        document_id: UUID,
        org_id: str,
        name: str | None,
        batches: Iterable[Sequence[Mapping[str, Any]]],
    ) -> None:
        """Store the records in `batches` as the only ones of the set `name`.

        Of several runs at the same time, the one that finishes first makes the
        others give up: the result is as if they had run before it.

        Raises:
            DocumentNotFoundError: if `org_id` has no document `document_id`, or
                it is being deleted, also if that happens during the run.
        """
        documents = await self._connection.collection(DOCUMENTS)
        records = await self._connection.collection(self._collection)
        writable = {
            "_id": document_id,
            "org_id": org_id,
            "status": {"$ne": DocumentStatus.DELETING.value},
        }
        run = uuid4()
        entry = {"collection": self._collection, "name": name, "run": run, "state": _WRITING}
        started = await documents.update_one(writable, {"$push": {"record_sets": entry}})
        if not started.matched_count:
            raise DocumentNotFoundError(document_id)

        may_go_on = {**writable, "record_sets": _run_in_state(run, _WRITING)}
        try:
            for batch in batches:
                await records.insert_many(
                    [{**record, "document_id": document_id, "run": run} for record in batch]
                )
                # A large table takes a while; don't finish it for nothing.
                if await documents.find_one(may_go_on, {"_id": 1}) is None:
                    break
            published = await documents.find_one_and_update(
                may_go_on,
                [{"$set": {"record_sets": self._with_current(name, run)}}],
                projection={"record_sets": 1},
                return_document=ReturnDocument.AFTER,
            )
        except BaseException:
            await self._give_up(document_id, run)
            raise

        if published is None:
            await self._discard(document_id, [run])
            if await documents.find_one(writable, {"_id": 1}) is None:
                raise DocumentNotFoundError(document_id)
            return
        obsolete = [
            other["run"]
            for other in published["record_sets"]
            if (other["collection"], other["name"], other["state"])
            == (self._collection, name, _OBSOLETE)
        ]
        try:
            await self._discard(document_id, obsolete)
        except PyMongoError:
            # The new records are in place, and the next run tries this again.
            logger.warning("Could not delete replaced records of document %s", document_id)

    async def read(
        self,
        document_id: UUID,
        org_id: str,
        name: str | None,
        load: Callable[[UUID], Awaitable[T]],
    ) -> T | None:
        """Return what `load` reads from the current run of the set `name`.

        Returns `None` if `org_id` has no such document, or it has no such set.
        """
        run = await self._current_run(document_id, org_id, name)
        while run is not None:
            result = await load(run)
            # If the run was replaced meanwhile, some records may have been missing.
            latest = await self._current_run(document_id, org_id, name)
            if latest == run:
                return result
            run = latest
        return None

    async def _current_run(self, document_id: UUID, org_id: str, name: str | None) -> UUID | None:
        documents = await self._connection.collection(DOCUMENTS)
        current = {"collection": self._collection, "name": name, "state": _CURRENT}
        document = await documents.find_one(
            {"_id": document_id, "org_id": org_id, "record_sets": {"$elemMatch": current}},
            {"record_sets.$": 1},
        )
        return None if document is None else document["record_sets"][0]["run"]

    def _with_current(self, name: str | None, run: UUID) -> dict[str, Any]:
        """The list of sets in which `run` is current and its predecessors are obsolete."""
        same_set = {
            "$and": [
                {"$eq": ["$$set.collection", self._collection]},
                {"$eq": ["$$set.name", {"$literal": name}]},
            ]
        }
        state = {
            "$switch": {
                "branches": [
                    {"case": {"$eq": ["$$set.run", run]}, "then": _CURRENT},
                    {"case": same_set, "then": _OBSOLETE},
                ],
                "default": "$$set.state",
            }
        }
        return {
            "$map": {
                "input": "$record_sets",
                "as": "set",
                "in": {"$mergeObjects": ["$$set", {"state": state}]},
            }
        }

    async def _give_up(self, document_id: UUID, run: UUID) -> None:
        """Remove a failed run, unless it is current after all.

        The update that publishes a run may fail with a lost connection although
        the server carried it out.
        """
        try:
            documents = await self._connection.collection(DOCUMENTS)
            await documents.update_one(
                {"_id": document_id, "record_sets": _run_in_state(run, _WRITING)},
                {"$set": {"record_sets.$.state": _OBSOLETE}},
            )
            current = await documents.find_one(
                {"_id": document_id, "record_sets": _run_in_state(run, _CURRENT)}, {"_id": 1}
            )
            if current is None:
                await self._discard(document_id, [run])
        except PyMongoError:
            # The error that ended the run matters more.
            logger.warning("Could not clean up after a failed run for document %s", document_id)

    async def _discard(self, document_id: UUID, runs: list[UUID]) -> None:
        """Delete the records of `runs`, then their entries."""
        if not runs:
            return
        records = await self._connection.collection(self._collection)
        await records.delete_many({"document_id": document_id, "run": {"$in": runs}})
        documents = await self._connection.collection(DOCUMENTS)
        await documents.update_one(
            {"_id": document_id}, {"$pull": {"record_sets": {"run": {"$in": runs}}}}
        )


def _run_in_state(run: UUID, state: str) -> dict[str, Any]:
    return {"$elemMatch": {"run": run, "state": state}}
