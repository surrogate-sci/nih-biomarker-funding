"""Minimal client for the NIH RePORTER API: fetch abstract text by application ID.

POST https://api.reporter.nih.gov/v2/projects/search with criteria
{"appl_ids": [...]}. NIH asks for at most one request per second and returns at
most 500 records per request. Large responses (~1 MB) repeatedly failed with
http.client.IncompleteRead through the network proxy, so batches are small and a
failed batch is split in half and retried.
"""

import json
import time
import urllib.request

API_URL = "https://api.reporter.nih.gov/v2/projects/search"
PAUSE_S = 1.1  # NIH's limit is one request per second
MAX_SINGLE_RETRIES = 4  # attempts for a one-ID batch before giving up


def _post(appl_ids: list[str]) -> dict:
    """One API request for these IDs; returns the decoded JSON response."""
    body = json.dumps(
        {
            "criteria": {"appl_ids": [int(a) for a in appl_ids]},
            "include_fields": ["ApplId", "AbstractText"],
            "offset": 0,
            "limit": 500,
        }
    ).encode()
    req = urllib.request.Request(
        API_URL, data=body, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        return json.load(resp)


def fetch_abstracts(
    appl_ids: list[str], batch_size: int = 100, pause_s: float = PAUSE_S
) -> dict[str, str]:
    """Return {appl_id: abstract_text} as stored by NIH, unmodified.

    IDs the API does not return are absent from the result. A batch that fails
    is split in half; a single ID that keeps failing raises the last error.
    """
    out: dict[str, str] = {}
    last_request = [float("-inf")]

    def request(ids: list[str]) -> dict:
        wait = last_request[0] + pause_s - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        last_request[0] = time.monotonic()
        return _post(ids)

    def fetch(ids: list[str], attempt: int = 0) -> None:
        try:
            data = request(ids)
        except Exception:
            if len(ids) > 1:
                mid = len(ids) // 2
                fetch(ids[:mid])
                fetch(ids[mid:])
                return
            if attempt + 1 >= MAX_SINGLE_RETRIES:
                raise
            time.sleep(5 * 2**attempt)
            fetch(ids, attempt + 1)
            return
        for rec in data.get("results", []):
            appl_id = str(rec.get("appl_id"))
            text = rec.get("abstract_text") or ""
            if text or appl_id not in out:
                out[appl_id] = text

    ids = list(dict.fromkeys(str(a) for a in appl_ids))
    for i in range(0, len(ids), batch_size):
        fetch(ids[i : i + batch_size])
    return out
