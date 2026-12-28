"""
Thin FastAPI Knowledge Controller.

Translates HTTP requests into Commands/Queries, dispatches to handlers,
and translates Result outputs into HTTP responses. Zero business logic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, BackgroundTasks, Depends, FastAPI, Request, status
from processing.application.commands.process_document import (
    ProcessDocumentCommand,
    ProcessDocumentHandler,
)
from processing.application.commands.process_knowledge_base import (
    ProcessKnowledgeBaseCommand,
    ProcessKnowledgeBaseHandler,
)
from processing.application.commands.purge_document import (
    PurgeDocumentCommand,
    PurgeDocumentHandler,
)
from processing.application.queries.search_knowledge import (
    SearchKnowledgeHandler,
    SearchKnowledgeQuery,
)
from shared.presentation.http import (
    AccessControl,
    Resource,
    get_access,
    get_read_access,
    http_error,
    inject,
    to_http_exception,
)

from knowledge.application.commands.create_knowledge_base import (
    CreateKnowledgeBaseCommand,
    CreateKnowledgeBaseHandler,
)
from knowledge.application.commands.delete_document import (
    DeleteDocumentCommand,
    DeleteDocumentHandler,
)
from knowledge.application.commands.recover_interrupted_processing import (
    RecoverInterruptedProcessingCommand,
    RecoverInterruptedProcessingHandler,
)
from knowledge.application.commands.reindex_knowledge_base import (
    ReindexKnowledgeBaseCommand,
    ReindexKnowledgeBaseHandler,
)
from knowledge.application.commands.upload_document import (
    UploadDocumentCommand,
    UploadDocumentHandler,
)
from knowledge.application.dto.knowledge_dto import DocumentDTO, KnowledgeBaseDTO
from knowledge.application.queries.get_document import (
    GetDocumentHandler,
    GetDocumentQuery,
)
from knowledge.application.queries.get_knowledge_base import (
    GetKnowledgeBaseHandler,
    GetKnowledgeBaseQuery,
)
from knowledge.application.queries.list_documents import (
    ListDocumentsHandler,
    ListDocumentsQuery,
)
from knowledge.application.queries.list_knowledge_bases import (
    ListKnowledgeBasesHandler,
    ListKnowledgeBasesQuery,
)
from knowledge.application.queries.search_metadata import (
    SearchMetadataHandler,
    SearchMetadataQuery,
)
from knowledge.domain.value_objects.document_file_type import (
    DocumentFileType,
    UnsupportedFileTypeError,
)
from knowledge.presentation.api.upload import FILE_UPLOAD_OPENAPI, read_uploaded_file
from knowledge.presentation.schemas.requests import (
    CreateKnowledgeBaseRequest,
    QueryKnowledgeBaseRequest,
    SearchMetadataRequest,
    UploadDocumentRequest,
)
from knowledge.presentation.schemas.responses import (
    ChunkResponse,
    DocumentMetadataResponse,
    DocumentResponse,
    KnowledgeBaseResponse,
    KnowledgePassageResponse,
    RetrievalPolicyResponse,
)

router = APIRouter(prefix="/knowledge-bases", tags=["Knowledge Management"])


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Before the first request, end the processing that a restart has interrupted."""
    # Safe because the application runs as a single process.
    async with app.state.database.session() as session:
        handler = app.state.registry.resolve(RecoverInterruptedProcessingHandler, session)
        await handler.handle(RecoverInterruptedProcessingCommand())
    yield


def _to_doc_response(dto: DocumentDTO) -> DocumentResponse:
    return DocumentResponse(
        id=dto.id,
        file_name=dto.file_name,
        status=dto.status,
        metadata=DocumentMetadataResponse(
            file_type=dto.metadata.file_type,
            size_bytes=dto.metadata.size_bytes,
            source_url=dto.metadata.source_url,
            mime_type=dto.metadata.mime_type,
            tags=dto.metadata.tags,
        ),
        chunk_count=dto.chunk_count,
        created_at=dto.created_at,
        error_message=dto.error_message,
        chunks=[
            ChunkResponse(
                id=c.id,
                text_content=c.text_content,
                sequence_index=c.sequence_index,
                token_count=c.token_count,
                embedding_id=c.embedding_id,
                created_at=c.created_at,
            )
            for c in dto.chunks
        ],
    )


def _to_kb_response(dto: KnowledgeBaseDTO) -> KnowledgeBaseResponse:
    return KnowledgeBaseResponse(
        id=dto.id,
        workspace_id=dto.workspace_id,
        name=dto.name,
        description=dto.description,
        status=dto.status,
        retrieval_policy=RetrievalPolicyResponse(
            top_k=dto.retrieval_policy.top_k,
            similarity_threshold=dto.retrieval_policy.similarity_threshold,
            strategy=dto.retrieval_policy.strategy,
            reranking_enabled=dto.retrieval_policy.reranking_enabled,
        ),
        document_count=dto.document_count,
        total_chunks=dto.total_chunks,
        version=dto.version,
        created_at=dto.created_at,
        documents=[_to_doc_response(d) for d in dto.documents],
    )


async def _process_knowledge_base(app: FastAPI, kb_id: str) -> None:
    """Run the reindexing in its own database session, independent of the finished request."""
    async with app.state.database.session() as session:
        handler = app.state.registry.resolve(ProcessKnowledgeBaseHandler, session)
        await handler.handle(ProcessKnowledgeBaseCommand(kb_id=kb_id))


@router.post(
    "",
    response_model=KnowledgeBaseResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new KnowledgeBase",
)
async def create_knowledge_base(
    request: CreateKnowledgeBaseRequest,
    access: AccessControl = Depends(get_access),
    handler: CreateKnowledgeBaseHandler = Depends(inject(CreateKnowledgeBaseHandler)),
) -> KnowledgeBaseResponse:
    """Endpoint dispatching CreateKnowledgeBaseCommand."""
    await access.require_workspace(request.workspace_id)
    command = CreateKnowledgeBaseCommand(
        workspace_id=request.workspace_id,
        name=request.name,
        description=request.description,
        top_k=request.top_k,
        similarity_threshold=request.similarity_threshold,
        strategy=request.strategy,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)

    return _to_kb_response(result.value)


@router.get(
    "/workspace/{workspace_id}",
    response_model=list[KnowledgeBaseResponse],
    status_code=status.HTTP_200_OK,
    summary="List the KnowledgeBases of a Workspace",
)
async def list_knowledge_bases(
    workspace_id: str,
    access: AccessControl = Depends(get_access),
    handler: ListKnowledgeBasesHandler = Depends(inject(ListKnowledgeBasesHandler)),
) -> list[KnowledgeBaseResponse]:
    """Endpoint dispatching ListKnowledgeBasesQuery."""
    await access.require_workspace(workspace_id)
    result = await handler.handle(ListKnowledgeBasesQuery(workspace_id=workspace_id))
    if result.is_failure:
        raise to_http_exception(result.error)

    return [_to_kb_response(kb) for kb in result.value]


@router.get(
    "/{kb_id}",
    response_model=KnowledgeBaseResponse,
    status_code=status.HTTP_200_OK,
    summary="Get KnowledgeBase details by ID",
)
async def get_knowledge_base(
    kb_id: str,
    access: AccessControl = Depends(get_access),
    handler: GetKnowledgeBaseHandler = Depends(inject(GetKnowledgeBaseHandler)),
) -> KnowledgeBaseResponse:
    """Endpoint dispatching GetKnowledgeBaseQuery."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    query = GetKnowledgeBaseQuery(kb_id=kb_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)

    return _to_kb_response(result.value)


@router.post(
    "/{kb_id}/documents",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register Document metadata without a file",
)
async def upload_document(
    kb_id: str,
    request: UploadDocumentRequest,
    access: AccessControl = Depends(get_access),
    handler: UploadDocumentHandler = Depends(inject(UploadDocumentHandler)),
) -> DocumentResponse:
    """Endpoint dispatching UploadDocumentCommand."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    command = UploadDocumentCommand(
        kb_id=kb_id,
        file_name=request.file_name,
        file_type=request.file_type,
        size_bytes=request.size_bytes,
        source_url=request.source_url,
        tags=request.tags,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)

    return _to_doc_response(result.value)


@router.post(
    "/{kb_id}/documents/upload",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload a file and make it searchable",
    openapi_extra=FILE_UPLOAD_OPENAPI,
)
async def upload_document_file(
    kb_id: str,
    http_request: Request,
    access: AccessControl = Depends(get_access),
    register_handler: UploadDocumentHandler = Depends(inject(UploadDocumentHandler)),
    process_handler: ProcessDocumentHandler = Depends(inject(ProcessDocumentHandler)),
    get_handler: GetDocumentHandler = Depends(inject(GetDocumentHandler)),
) -> DocumentResponse:
    """Register, store and process a file.

    Responds once processing has finished. A file that cannot be processed still creates a
    document, with status FAILED and the reason in ``error_message``.
    """
    workspace_id = await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    file_name, content = await read_uploaded_file(
        http_request, http_request.app.state.settings.max_upload_bytes
    )
    try:
        file_type = DocumentFileType.detect(file_name, content)
    except UnsupportedFileTypeError as exc:
        raise http_error("UNSUPPORTED_MEDIA_TYPE", str(exc)) from None

    registered = await register_handler.handle(
        UploadDocumentCommand(
            kb_id=kb_id, file_name=file_name, file_type=file_type.value, size_bytes=len(content)
        )
    )
    if registered.is_failure:
        raise to_http_exception(registered.error)
    document_id = registered.value.id

    processed = await process_handler.handle(
        ProcessDocumentCommand(
            workspace_id=workspace_id, document_id=document_id, content=content
        )
    )
    if processed.is_failure:
        raise to_http_exception(processed.error)

    result = await get_handler.handle(GetDocumentQuery(kb_id=kb_id, document_id=document_id))
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_doc_response(result.value)


@router.get(
    "/{kb_id}/documents/{document_id}",
    response_model=DocumentResponse,
    status_code=status.HTTP_200_OK,
    summary="Get a Document with the text extracted from it",
)
async def get_document(
    kb_id: str,
    document_id: str,
    access: AccessControl = Depends(get_access),
    handler: GetDocumentHandler = Depends(inject(GetDocumentHandler)),
) -> DocumentResponse:
    """Endpoint dispatching GetDocumentQuery."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    result = await handler.handle(
        GetDocumentQuery(kb_id=kb_id, document_id=document_id, include_chunks=True)
    )
    if result.is_failure:
        raise to_http_exception(result.error)

    return _to_doc_response(result.value)


@router.delete(
    "/{kb_id}/documents/{document_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete Document with its file and vectors",
)
async def delete_document(
    kb_id: str,
    document_id: str,
    access: AccessControl = Depends(get_access),
    purge_handler: PurgeDocumentHandler = Depends(inject(PurgeDocumentHandler)),
    handler: DeleteDocumentHandler = Depends(inject(DeleteDocumentHandler)),
) -> None:
    """Endpoint dispatching DeleteDocumentCommand."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    purged = await purge_handler.handle(
        PurgeDocumentCommand(kb_id=kb_id, document_id=document_id)
    )
    if purged.is_failure:
        raise to_http_exception(purged.error)

    command = DeleteDocumentCommand(kb_id=kb_id, document_id=document_id)
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)


@router.post(
    "/{kb_id}/reindex",
    response_model=KnowledgeBaseResponse,
    status_code=status.HTTP_200_OK,
    summary="Process all documents again in the background",
)
async def reindex_knowledge_base(
    kb_id: str,
    http_request: Request,
    background: BackgroundTasks,
    access: AccessControl = Depends(get_access),
    handler: ReindexKnowledgeBaseHandler = Depends(inject(ReindexKnowledgeBaseHandler)),
) -> KnowledgeBaseResponse:
    """Endpoint dispatching ReindexKnowledgeBaseCommand.

    The KnowledgeBase stays INDEXING until all documents are done, then becomes ACTIVE, or
    DEGRADED if any document failed. Repeating the call recovers from an interrupted run.
    """
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    command = ReindexKnowledgeBaseCommand(kb_id=kb_id)
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)

    background.add_task(_process_knowledge_base, http_request.app, kb_id)
    return _to_kb_response(result.value)


@router.get(
    "/{kb_id}/documents",
    response_model=list[DocumentResponse],
    status_code=status.HTTP_200_OK,
    summary="List all Documents in KnowledgeBase",
)
async def list_documents(
    kb_id: str,
    access: AccessControl = Depends(get_access),
    handler: ListDocumentsHandler = Depends(inject(ListDocumentsHandler)),
) -> list[DocumentResponse]:
    """Endpoint dispatching ListDocumentsQuery."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    query = ListDocumentsQuery(kb_id=kb_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)

    return [_to_doc_response(d) for d in result.value]


@router.post(
    "/{kb_id}/search",
    response_model=list[DocumentResponse],
    status_code=status.HTTP_200_OK,
    summary="Search Document metadata tags (non-vector filter)",
)
async def search_metadata(
    kb_id: str,
    request: SearchMetadataRequest,
    access: AccessControl = Depends(get_read_access),
    handler: SearchMetadataHandler = Depends(inject(SearchMetadataHandler)),
) -> list[DocumentResponse]:
    """Endpoint dispatching SearchMetadataQuery."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    query = SearchMetadataQuery(
        kb_id=kb_id,
        file_type=request.file_type,
        tag_key=request.tag_key,
        tag_value=request.tag_value,
    )
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)

    return [_to_doc_response(d) for d in result.value]


@router.post(
    "/{kb_id}/query",
    response_model=list[KnowledgePassageResponse],
    status_code=status.HTTP_200_OK,
    summary="Find passages that answer a question",
)
async def query_knowledge_base(
    kb_id: str,
    request: QueryKnowledgeBaseRequest,
    access: AccessControl = Depends(get_read_access),
    handler: SearchKnowledgeHandler = Depends(inject(SearchKnowledgeHandler)),
) -> list[KnowledgePassageResponse]:
    """Endpoint dispatching SearchKnowledgeQuery."""
    await access.require(Resource.KNOWLEDGE_BASE, kb_id)
    result = await handler.handle(
        SearchKnowledgeQuery(kb_id=kb_id, text=request.query, top_k=request.top_k)
    )
    if result.is_failure:
        raise to_http_exception(result.error)

    return [
        KnowledgePassageResponse(
            text=p.text, score=p.score, document_id=p.document_id, file_name=p.file_name
        )
        for p in result.value
    ]
