"""
GenerateEmbeddings Command and CommandHandler.
"""

from __future__ import annotations

from dataclasses import dataclass

from shared.kernel.cqrs import Command, CommandHandler
from shared.kernel.result import Error, Result

from processing.domain.errors import EmbeddingProviderError
from processing.domain.ports.embedding_port import EmbeddingPort
from processing.domain.value_objects.embedding_strategy import EmbeddingStrategy


@dataclass(frozen=True)
class GenerateEmbeddingsCommand(Command):
    """Command requesting embedding generation for text chunks."""

    texts: tuple[str, ...]


class GenerateEmbeddingsHandler(CommandHandler[GenerateEmbeddingsCommand, tuple[tuple[float, ...], ...]]):
    """Handler executing GenerateEmbeddingsCommand with the configured embedding strategy."""

    def __init__(
        self, embedding_port: EmbeddingPort, embedding_strategy: EmbeddingStrategy
    ) -> None:
        self._embedding = embedding_port
        self._strategy = embedding_strategy

    async def handle(self, command: GenerateEmbeddingsCommand) -> Result[tuple[tuple[float, ...], ...]]:
        """Execute embedding generation."""
        if not command.texts:
            return Result.fail(Error("VALIDATION_ERROR", "Texts list cannot be empty"))

        try:
            vectors = await self._embedding.generate_embeddings(
                list(command.texts), self._strategy
            )
        except EmbeddingProviderError as err:
            return Result.fail(Error("LLM_PROVIDER_ERROR", str(err)))

        tuple_vectors = tuple(tuple(v) for v in vectors)
        return Result.ok(tuple_vectors)
