"""Minimal client for the NIH RePORTER API: fetch abstract text by application ID.

POST https://api.reporter.nih.gov/v2/projects/search with criteria
{"appl_ids": [...]}. NIH asks for at most one request per second and returns at
most 500 records per request, so batches are capped at 500 IDs and each batch
is paged with offset/limit until the reported total is reached.

Errors:
- HTTP 429: wait (Retry-After if given, else exponential backoff), retry;
  still 429 after MAX_RETRIES attempts raises.
- Other HTTP 4xx: raised at once; the request itself is wrong.
- Network errors, truncated reads, HTTP 5xx: the batch is split in half and
  retried; a single ID that keeps failing raises the last error.
- IDs that are not integers (after removing a trailing ".0") raise ValueError
  before any request is made.
"""

import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterable

API_URL = "https://api.reporter.nih.gov/v2/projects/search"
PAUSE_S = 1.1  # NIH's limit is one request per second
MAX_RECORDS = 500  # API maximum records per request
MAX_RETRIES = 4  # attempts for one request before giving up


class NonRetryableError(RuntimeError):
    """The API rejected the request (HTTP 4xx), or kept answering 429."""


def normalize_int(value, what: str = "value") -> int:
    """Parse an ID or fiscal year written as "7470733", "7470733.0" or 2008.0."""
    s = str(value).strip()
    if s.endswith(".0"):
        s = s[:-2]
    if not s.isdigit():
        raise ValueError(f"bad {what}: {value!r}")
    return int(s)


def _post(appl_ids: list[int], offset: int, limit: int) -> dict:
    """One API request; returns the decoded JSON response."""
    body = json.dumps(
        {
            "criteria": {"appl_ids": appl_ids},
            "include_fields": ["ApplId", "AbstractText"],
            "offset": offset,
            "limit": limit,
        }
    ).encode()
    req = urllib.request.Request(
        API_URL, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)


def _retry_after(err: urllib.error.HTTPError, attempt: int) -> float:
    try:
        return float(err.headers.get("Retry-After"))
    except (TypeError, ValueError, AttributeError):
        return 5.0 * 2**attempt


RETRYABLE = (urllib.error.URLError, http.client.HTTPException, TimeoutError, OSError)


def iter_abstract_batches(
    appl_ids: Iterable,
    batch_size: int = 100,
    pause_s: float = PAUSE_S,
    post: Callable[[list[int], int, int], dict] = _post,
    sleep: Callable[[float], None] = time.sleep,
) -> Iterable[dict[str, str | None]]:
    """Yield {appl_id: abstract_text or None} for each completed request group.

    Every ID of a yielded group is a key: None means the API returned no record
    for it; "" means a record with no abstract. Texts are as stored by NIH.
    """
    if not 1 <= batch_size <= MAX_RECORDS:
        raise ValueError(f"batch_size must be 1..{MAX_RECORDS}, got {batch_size}")
    ids = list(dict.fromkeys(normalize_int(a, "application ID") for a in appl_ids))
    last_request = [float("-inf")]

    def request(batch: list[int], offset: int) -> dict:
        for attempt in range(MAX_RETRIES):
            wait = last_request[0] + pause_s - time.monotonic()
            if wait > 0:
                sleep(wait)
            last_request[0] = time.monotonic()
            try:
                return post(batch, offset, MAX_RECORDS)
            except urllib.error.HTTPError as err:
                if err.code == 429:
                    if attempt + 1 >= MAX_RETRIES:
                        raise NonRetryableError("HTTP 429 after retries") from err
                    sleep(_retry_after(err, attempt))
                    continue
                if 400 <= err.code < 500:
                    raise NonRetryableError(f"HTTP {err.code}: {err.reason}") from err
                raise  # 5xx: caller splits and retries
        raise AssertionError("unreachable")

    def fetch_pages(batch: list[int]) -> dict[str, str | None]:
        out: dict[str, str | None] = {str(a): None for a in batch}
        offset = 0
        while True:
            data = request(batch, offset)
            results = data.get("results") or []
            for rec in results:
                key = str(rec.get("appl_id"))
                text = rec.get("abstract_text") or ""
                if text or out.get(key) is None:
                    out[key] = text
            offset += len(results)
            total = (data.get("meta") or {}).get("total", 0)
            if not results or offset >= total:
                return out

    def fetch(batch: list[int], attempt: int = 0):
        try:
            yield fetch_pages(batch)
        except NonRetryableError:
            raise
        except RETRYABLE:
            if len(batch) > 1:
                mid = len(batch) // 2
                yield from fetch(batch[:mid])
                yield from fetch(batch[mid:])
                return
            if attempt + 1 >= MAX_RETRIES:
                raise
            sleep(5 * 2**attempt)
            yield from fetch(batch, attempt + 1)

    for i in range(0, len(ids), batch_size):
        yield from fetch(ids[i : i + batch_size])


def fetch_abstracts(appl_ids: Iterable, **kwargs) -> dict[str, str | None]:
    """All batches of iter_abstract_batches() merged into one dict."""
    out: dict[str, str | None] = {}
    for group in iter_abstract_batches(appl_ids, **kwargs):
        out.update(group)
    return out
