"""
Thin FastAPI Processing Controller.

Translates HTTP requests into Commands/Queries, dispatches to handlers,
and translates Result outputs into HTTP responses. Zero business logic.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, status
from shared.presentation.http import (
    AccessControl,
    Resource,
    get_access,
    get_read_access,
    inject,
    to_http_exception,
)

from processing.application.commands.aggregate_behavior_patterns import (
    AggregateBehaviorPatternsCommand,
    AggregateBehaviorPatternsHandler,
)
from processing.application.commands.analyze_conversation import (
    AnalyzeConversationCommand,
    AnalyzeConversationHandler,
)
from processing.application.commands.chunk_document import (
    ChunkDocumentCommand,
    ChunkDocumentHandler,
)
from processing.application.commands.detect_behavior_patterns import (
    DetectBehaviorPatternsCommand,
    DetectBehaviorPatternsHandler,
)
from processing.application.commands.generate_embeddings import (
    GenerateEmbeddingsCommand,
    GenerateEmbeddingsHandler,
)
from processing.application.commands.process_document import (
    ProcessDocumentCommand,
    ProcessDocumentHandler,
)
from processing.application.dto.conversation_analysis_dto import (
    ConversationAnalysisDTO,
    ConversationPatternDTO,
)
from processing.application.dto.processing_dto import ProcessingJobDTO
from processing.application.queries.get_behavior_patterns import (
    GetBehaviorPatternsHandler,
    GetBehaviorPatternsQuery,
)
from processing.application.queries.get_conversation_analysis import (
    GetConversationAnalysisHandler,
    GetConversationAnalysisQuery,
)
from processing.application.queries.get_processing_job import (
    GetProcessingJobHandler,
    GetProcessingJobQuery,
)
from processing.application.queries.list_processing_jobs import (
    ListProcessingJobsHandler,
    ListProcessingJobsQuery,
)
from processing.presentation.schemas.requests import (
    AnalyzeConversationRequest,
    ChunkDocumentRequest,
    DetectBehaviorPatternsRequest,
    GenerateEmbeddingsRequest,
    ProcessDocumentRequest,
)
from processing.presentation.schemas.responses import (
    AnalysisResultResponse,
    BehavioralSignalResponse,
    ChunkDocumentResponse,
    ChunkingStrategyResponse,
    ConversationAnalysisResponse,
    ConversationPatternResponse,
    EmbeddingStrategyResponse,
    GenerateEmbeddingsResponse,
    ProcessingJobResponse,
    ProcessingResultResponse,
    ProcessingTaskResponse,
)

router = APIRouter(prefix="/processing", tags=["Knowledge & Conversation Processing"])


def _to_job_response(dto: ProcessingJobDTO) -> ProcessingJobResponse:
    chunking = ChunkingStrategyResponse(
        strategy_type=dto.chunking_strategy.strategy_type,
        chunk_size=dto.chunking_strategy.chunk_size,
        chunk_overlap=dto.chunking_strategy.chunk_overlap,
    )

    embedding = EmbeddingStrategyResponse(
        model_name=dto.embedding_strategy.model_name,
        dimension=dto.embedding_strategy.dimension,
    )

    tasks = []
    for t in dto.tasks:
        res = None
        if t.result is not None:
            res = ProcessingResultResponse(
                output_count=t.result.output_count,
                execution_time_seconds=t.result.execution_time_seconds,
                metrics=t.result.metrics,
                metadata=t.result.metadata,
            )
        tasks.append(
            ProcessingTaskResponse(
                id=t.id,
                task_type=t.task_type,
                order=t.order,
                status=t.status,
                result=res,
                error_message=t.error_message,
            )
        )

    return ProcessingJobResponse(
        id=dto.id,
        workspace_id=dto.workspace_id,
        document_id=dto.document_id,
        status=dto.status,
        chunking_strategy=chunking,
        embedding_strategy=embedding,
        tasks=tasks,
        chunk_references=list(dto.chunk_references),
        vector_references=list(dto.vector_references),
        error_message=dto.error_message,
        version=dto.version,
        created_at=dto.created_at,
    )


def _to_pattern_response(dto: ConversationPatternDTO) -> ConversationPatternResponse:
    return ConversationPatternResponse(
        id=dto.id,
        pattern_name=dto.pattern_name,
        category=dto.category,
        description=dto.description,
        frequency=dto.frequency,
        confidence=dto.confidence,
        sample_signal_ids=list(dto.sample_signal_ids),
        conversation_references=list(dto.conversation_references),
    )


def _to_analysis_response(dto: ConversationAnalysisDTO) -> ConversationAnalysisResponse:
    res = None
    if dto.result is not None:
        res = AnalysisResultResponse(
            signals_count=dto.result.signals_count,
            patterns_count=dto.result.patterns_count,
            execution_time_seconds=dto.result.execution_time_seconds,
            summary=dto.result.summary,
            metadata=dto.result.metadata,
        )

    signals = [
        BehavioralSignalResponse(
            id=s.id,
            category=s.category,
            signal_type=s.signal_type,
            description=s.description,
            confidence=s.confidence,
            source_message_id=s.source_message_id,
            evidence_text=s.evidence_text,
        )
        for s in dto.signals
    ]

    patterns = [_to_pattern_response(p) for p in dto.patterns]

    return ConversationAnalysisResponse(
        id=dto.id,
        workspace_id=dto.workspace_id,
        conversation_id=dto.conversation_id,
        status=dto.status,
        signals=signals,
        patterns=patterns,
        result=res,
        error_message=dto.error_message,
        version=dto.version,
        created_at=dto.created_at,
    )


@router.post(
    "/process",
    response_model=ProcessingJobResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Process the stored file of a Document again",
)
async def process_document(
    request: ProcessDocumentRequest,
    access: AccessControl = Depends(get_access),
    handler: ProcessDocumentHandler = Depends(inject(ProcessDocumentHandler)),
) -> ProcessingJobResponse:
    """Endpoint dispatching ProcessDocumentCommand."""
    await access.require_workspace(request.workspace_id)
    command = ProcessDocumentCommand(
        workspace_id=request.workspace_id,
        document_id=request.document_id,
        chunk_size=request.chunk_size,
        chunk_overlap=request.chunk_overlap,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_job_response(result.value)


@router.post(
    "/chunk",
    dependencies=[Depends(get_read_access)],
    response_model=ChunkDocumentResponse,
    status_code=status.HTTP_200_OK,
    summary="Chunk document text",
)
async def chunk_document(
    request: ChunkDocumentRequest,
    handler: ChunkDocumentHandler = Depends(inject(ChunkDocumentHandler)),
) -> ChunkDocumentResponse:
    """Endpoint dispatching ChunkDocumentCommand."""
    command = ChunkDocumentCommand(
        text=request.text,
        chunk_size=request.chunk_size,
        chunk_overlap=request.chunk_overlap,
        strategy_type=request.strategy_type,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return ChunkDocumentResponse(chunks=list(result.value))


@router.post(
    "/embed",
    dependencies=[Depends(get_access)],
    response_model=GenerateEmbeddingsResponse,
    status_code=status.HTTP_200_OK,
    summary="Generate vector embeddings",
)
async def generate_embeddings(
    request: GenerateEmbeddingsRequest,
    handler: GenerateEmbeddingsHandler = Depends(inject(GenerateEmbeddingsHandler)),
) -> GenerateEmbeddingsResponse:
    """Endpoint dispatching GenerateEmbeddingsCommand."""
    command = GenerateEmbeddingsCommand(
        texts=tuple(request.texts),
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return GenerateEmbeddingsResponse(vectors=[list(v) for v in result.value])


@router.get(
    "/jobs/{job_id}",
    response_model=ProcessingJobResponse,
    status_code=status.HTTP_200_OK,
    summary="Get ProcessingJob details",
)
async def get_processing_job(
    job_id: str,
    access: AccessControl = Depends(get_access),
    handler: GetProcessingJobHandler = Depends(inject(GetProcessingJobHandler)),
) -> ProcessingJobResponse:
    """Endpoint dispatching GetProcessingJobQuery."""
    await access.require(Resource.PROCESSING_JOB, job_id)
    query = GetProcessingJobQuery(job_id=job_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_job_response(result.value)


@router.get(
    "/jobs",
    response_model=list[ProcessingJobResponse],
    status_code=status.HTTP_200_OK,
    summary="List ProcessingJobs by Workspace",
)
async def list_processing_jobs(
    workspace_id: str,
    access: AccessControl = Depends(get_access),
    handler: ListProcessingJobsHandler = Depends(inject(ListProcessingJobsHandler)),
) -> list[ProcessingJobResponse]:
    """Endpoint dispatching ListProcessingJobsQuery."""
    await access.require_workspace(workspace_id)
    query = ListProcessingJobsQuery(workspace_id=workspace_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_job_response(j) for j in result.value]


# ── Conversation Analysis Endpoints ─────────────────────────────────────


@router.post(
    "/analyze-conversation",
    response_model=ConversationAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Analyze completed conversation",
)
async def analyze_conversation(
    request: AnalyzeConversationRequest,
    access: AccessControl = Depends(get_access),
    handler: AnalyzeConversationHandler = Depends(inject(AnalyzeConversationHandler)),
) -> ConversationAnalysisResponse:
    """Endpoint dispatching AnalyzeConversationCommand."""
    await access.require_workspace(request.workspace_id)
    await access.require(Resource.CONVERSATION, request.conversation_id)
    command = AnalyzeConversationCommand(
        workspace_id=request.workspace_id,
        conversation_id=request.conversation_id,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_analysis_response(result.value)


@router.post(
    "/detect-patterns",
    response_model=list[ConversationPatternResponse],
    status_code=status.HTTP_200_OK,
    summary="Detect behavior patterns in messages",
)
async def detect_behavior_patterns(
    request: DetectBehaviorPatternsRequest,
    access: AccessControl = Depends(get_access),
    handler: DetectBehaviorPatternsHandler = Depends(inject(DetectBehaviorPatternsHandler)),
) -> list[ConversationPatternResponse]:
    """Endpoint dispatching DetectBehaviorPatternsCommand."""
    if request.conversation_id:
        await access.require(Resource.CONVERSATION, request.conversation_id)
    command = DetectBehaviorPatternsCommand(
        messages=tuple(m.model_dump() for m in request.messages),
        conversation_id=request.conversation_id,
    )
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_pattern_response(p) for p in result.value]


@router.post(
    "/aggregate-patterns",
    response_model=list[ConversationPatternResponse],
    status_code=status.HTTP_200_OK,
    summary="Aggregate behavior patterns across workspace",
)
async def aggregate_behavior_patterns(
    workspace_id: str,
    access: AccessControl = Depends(get_read_access),
    handler: AggregateBehaviorPatternsHandler = Depends(inject(AggregateBehaviorPatternsHandler)),
) -> list[ConversationPatternResponse]:
    """Endpoint dispatching AggregateBehaviorPatternsCommand."""
    await access.require_workspace(workspace_id)
    command = AggregateBehaviorPatternsCommand(workspace_id=workspace_id)
    result = await handler.handle(command)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_pattern_response(p) for p in result.value]


@router.get(
    "/analyses/{analysis_id}",
    response_model=ConversationAnalysisResponse,
    status_code=status.HTTP_200_OK,
    summary="Get ConversationAnalysis details",
)
async def get_conversation_analysis(
    analysis_id: str,
    access: AccessControl = Depends(get_access),
    handler: GetConversationAnalysisHandler = Depends(inject(GetConversationAnalysisHandler)),
) -> ConversationAnalysisResponse:
    """Endpoint dispatching GetConversationAnalysisQuery."""
    await access.require(Resource.ANALYSIS, analysis_id)
    query = GetConversationAnalysisQuery(analysis_id=analysis_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return _to_analysis_response(result.value)


@router.get(
    "/patterns",
    response_model=list[ConversationPatternResponse],
    status_code=status.HTTP_200_OK,
    summary="Get behavior patterns by workspace",
)
async def get_behavior_patterns(
    workspace_id: str,
    access: AccessControl = Depends(get_access),
    handler: GetBehaviorPatternsHandler = Depends(inject(GetBehaviorPatternsHandler)),
) -> list[ConversationPatternResponse]:
    """Endpoint dispatching GetBehaviorPatternsQuery."""
    await access.require_workspace(workspace_id)
    query = GetBehaviorPatternsQuery(workspace_id=workspace_id)
    result = await handler.handle(query)
    if result.is_failure:
        raise to_http_exception(result.error)
    return [_to_pattern_response(p) for p in result.value]
