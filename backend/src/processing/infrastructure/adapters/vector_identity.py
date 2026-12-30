"""
Stable vector identifiers shared by the vector store adapters.
"""

from __future__ import annotations

import uuid
from typing import Any

_NAMESPACE = uuid.UUID("6f0b0c57-6f3e-4d55-9f0e-0f0a5b0c2d11")


def vector_id(payload: dict[str, Any]) -> str:
    """Derive the id from document and chunk, so storing a chunk again replaces its vector."""
    return str(uuid.uuid5(_NAMESPACE, f"{payload['document_id']}/{payload['chunk_ref']}"))
