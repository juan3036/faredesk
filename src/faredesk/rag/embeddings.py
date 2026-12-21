"""Local text embeddings with fastembed (ONNX, no API key, runs on the CPU)."""

from collections.abc import Iterable

from fastembed import TextEmbedding

# Multilingual (customers write in Spanish, the documents are in English) and 384 dimensions,
# the size of fare_rule_chunks.embedding.
DEFAULT_MODEL = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
EMBEDDING_DIMENSIONS = 384
DEFAULT_BATCH_SIZE = 64


class Embedder:
    """Wraps a fastembed model. The model files are downloaded on first use and cached."""

    def __init__(
        self, model_name: str = DEFAULT_MODEL, batch_size: int = DEFAULT_BATCH_SIZE
    ) -> None:
        self.model_name = model_name
        self.batch_size = batch_size
        self._model = TextEmbedding(model_name=model_name)

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        """Embed the texts to store, in batches of `batch_size`."""
        if not texts:
            return []
        return _to_lists(self._model.passage_embed(texts, batch_size=self.batch_size))

    def embed_query(self, text: str) -> list[float]:
        """Embed one search query."""
        return _to_lists(self._model.query_embed(text))[0]


def _to_lists(vectors: Iterable[object]) -> list[list[float]]:
    """fastembed yields numpy arrays; plain floats keep numpy out of the callers."""
    result: list[list[float]] = []
    for vector in vectors:
        values = [float(value) for value in vector]  # pyright: ignore[reportGeneralTypeIssues]
        if len(values) != EMBEDDING_DIMENSIONS:
            raise ValueError(
                f"Expected {EMBEDDING_DIMENSIONS} dimensions, the model returned {len(values)}."
            )
        result.append(values)
    return result
