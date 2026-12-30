"""
Where the uploaded files of a job are kept while it needs them.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable

from processing.domain.ports.object_storage_port import ObjectStoragePort
from shared.kernel.value_objects import WorkspaceId

from cloning.domain.cloning_job import ConversationSource

logger = logging.getLogger(__name__)


def bucket_of(workspace_id: WorkspaceId) -> str:
    return f"workspace-{workspace_id}"


async def delete_files(
    storage: ObjectStoragePort, workspace_id: WorkspaceId, sources: Iterable[ConversationSource]
) -> None:
    """Delete the files that still exist. A file that cannot be deleted is only logged."""
    for source in sources:
        try:
            await storage.delete_object(bucket_of(workspace_id), source.storage_key)
        except OSError:
            logger.exception("The uploaded file %s is left behind", source.storage_key)
