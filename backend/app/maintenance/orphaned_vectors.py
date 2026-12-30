"""Removes vectors whose document no longer exists.

Deleting a document used to leave its vectors behind, where chat could still
quote them. Run from `backend/`, for one organization at a time:

    python -m app.maintenance.orphaned_vectors --org-id ORG            # only report
    python -m app.maintenance.orphaned_vectors --org-id ORG --delete   # report, then remove

It works on whatever database and vector store the environment and
`system_config` point at. Running it again is safe.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence
from uuid import UUID

from app.core.repository_factory import get_repository_factory
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import IVectorStore


async def clean_up(
    org_id: str, vector_store: IVectorStore, repository: IDocumentRepository, *, delete: bool
) -> dict[UUID, str]:
    """Report `org_id`'s orphaned documents, and remove their vectors if `delete`.

    Returns the id and source name of each orphan found.
    """
    # Vectors first: a document's row exists before its vectors do, so one
    # uploaded in between can't be mistaken for an orphan.
    stored = await vector_store.list_documents(org_id)
    existing = {document.id for document in await repository.list_by_org(org_id)}
    orphans = {doc_id: source for doc_id, source in stored.items() if doc_id not in existing}

    print(
        f"Organization {org_id}: {len(existing)} documents in the database, "
        f"{len(stored)} with vectors, {len(orphans)} of those orphaned."
    )
    for doc_id, source in orphans.items():
        print(f"  {doc_id}  {source}")
    if not delete:
        if orphans:
            print("Nothing was removed. Add --delete to remove these vectors.")
        return orphans
    for doc_id in orphans:
        await vector_store.delete(doc_id, org_id)
        print(f"Removed the vectors of {doc_id}")
    return orphans


async def _run(org_id: str, *, delete: bool) -> None:
    await clean_up(
        org_id,
        await get_vector_store_factory().get(),
        await get_repository_factory().get_document_repository(),
        delete=delete,
    )


def main(argv: Sequence[str] | None = None) -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="Remove vectors whose document no longer exists.")
    parser.add_argument(
        "--org-id", required=True, help="organization to check (the user id if a user has none)"
    )
    parser.add_argument("--delete", action="store_true", help="remove them, not just report")
    args = parser.parse_args(argv)
    if not args.org_id.strip():
        parser.error("--org-id must not be blank")
    asyncio.run(_run(args.org_id, delete=args.delete))


if __name__ == "__main__":
    main()
