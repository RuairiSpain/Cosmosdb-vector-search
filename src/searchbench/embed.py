"""Azure OpenAI embeddings with Entra ID auth. One model, one dimension, used for both engines."""
from __future__ import annotations

from functools import lru_cache

from azure.identity import get_bearer_token_provider
from openai import AzureOpenAI

from .config import Settings
from .identity import credential


@lru_cache(maxsize=1)
def _client(endpoint: str, api_version: str) -> AzureOpenAI:
    provider = get_bearer_token_provider(credential(), "https://cognitiveservices.azure.com/.default")
    return AzureOpenAI(azure_endpoint=endpoint, api_version=api_version,
                       azure_ad_token_provider=provider, max_retries=10)


def embed(texts: list[str], settings: Settings, batch: int = 64) -> list[list[float]]:
    client = _client(settings.aoai_endpoint, settings.aoai_api_version)
    out: list[list[float]] = []
    for i in range(0, len(texts), batch):
        resp = client.embeddings.create(model=settings.embedding_deployment, input=texts[i:i + batch],
                                        dimensions=settings.vector_dimensions)
        out += [d.embedding for d in sorted(resp.data, key=lambda d: d.index)]
    return out


def chat_client(settings: Settings) -> AzureOpenAI:
    return _client(settings.aoai_endpoint, settings.aoai_api_version)
