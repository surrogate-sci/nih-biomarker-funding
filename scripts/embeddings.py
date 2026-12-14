"""Embedding cosine similarity between pairs of texts, with a cost guard.

Embeddings are requested through the project's LiteLLM proxy with the openai
SDK (OpenAI-compatible /embeddings endpoint). Connection settings come from the
environment variables LITELLM_BASE_URL and LITELLM_API_KEY, loaded at runtime
with scripts.utils.load_env(); their values are never printed.

Cost guard: before any request, the projected token count is bounded above by
the UTF-8 byte count of the inputs (no tokenizer produces more tokens than
bytes). If bytes x price exceeds the limit, nothing is sent. The actual token
count is taken from the API responses.
"""

import math
import os
from collections.abc import Callable

ENV_VARS = ("LITELLM_BASE_URL", "LITELLM_API_KEY")
MAX_INPUT_BYTES = 8191 * 4  # stay clear of the 8,191-token input limit

# embed_fn(texts) -> (vectors, tokens used)
EmbedFn = Callable[[list[str]], tuple[list[list[float]], int]]


class CostLimitExceeded(RuntimeError):
    pass


def projected_tokens(texts: list[str]) -> int:
    """Upper bound on tokens: total UTF-8 bytes of the (clipped) inputs."""
    return sum(len(clip(t).encode("utf-8")) for t in texts)


def clip(text: str) -> str:
    """Clip a text to MAX_INPUT_BYTES of UTF-8 (whole characters)."""
    b = text.encode("utf-8")
    if len(b) <= MAX_INPUT_BYTES:
        return text
    return b[:MAX_INPUT_BYTES].decode("utf-8", errors="ignore")


def cosine(u: list[float], v: list[float]) -> float:
    dot = sum(a * b for a, b in zip(u, v))
    nu = math.sqrt(sum(a * a for a in u))
    nv = math.sqrt(sum(b * b for b in v))
    return dot / (nu * nv) if nu and nv else 0.0


def litellm_embed_fn(model: str, batch: int = 100) -> EmbedFn:
    """An EmbedFn calling `model` on the LiteLLM proxy (openai SDK)."""
    missing = [v for v in ENV_VARS if not os.environ.get(v)]
    if missing:
        raise SystemExit(f"environment variables not set: {', '.join(missing)}")
    from openai import OpenAI  # imported here: only the live run needs the SDK

    client = OpenAI(
        base_url=os.environ["LITELLM_BASE_URL"], api_key=os.environ["LITELLM_API_KEY"]
    )

    def embed(texts: list[str]) -> tuple[list[list[float]], int]:
        vectors, tokens = [], 0
        for i in range(0, len(texts), batch):
            resp = client.embeddings.create(model=model, input=texts[i : i + batch])
            data = sorted(resp.data, key=lambda d: d.index)
            vectors.extend(d.embedding for d in data)
            tokens += resp.usage.prompt_tokens if resp.usage else 0
        return vectors, tokens

    return embed


def pair_cosines(
    pairs: dict[str, tuple[str, str]],
    embed: EmbedFn,
    price_per_mtok: float,
    max_cost: float,
) -> tuple[dict[str, float], int]:
    """{id: cosine(bulk, api)} for each pair, and the tokens used.

    Raises CostLimitExceeded before any request if the projected cost
    (bytes as tokens x price) is above max_cost.
    """
    ids = list(pairs)
    texts = [clip(t) for i in ids for t in pairs[i]]
    projected = projected_tokens(texts) * price_per_mtok / 1e6
    if projected > max_cost:
        raise CostLimitExceeded(
            f"projected cost ${projected:.4f} > ${max_cost:.2f} "
            f"({projected_tokens(texts)} tokens upper bound)"
        )
    vectors, tokens = embed(texts)
    out = {i: cosine(vectors[2 * k], vectors[2 * k + 1]) for k, i in enumerate(ids)}
    return out, tokens
