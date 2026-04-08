"""
LLM request queue — serialises all LocalAI agent calls.

Both fast_desk and smc_desk must route through this module instead of
posting to the LocalAI endpoint directly.  The queue prevents concurrent
requests from saturating the model worker (LocalAI runs one inference at
a time per model slot).

Usage
-----
    from orchestrator.llm_queue import llm_queue

    content = await llm_queue.submit(agent_name, message, timeout_s=120)
    # content is the raw response string from LocalAI, or a synthesised
    # wait-sentinel string on timeout / error.

Timeout / error contract
------------------------
On timeout or any HTTP/network failure, submit() returns:
    <o>{"decision": "wait", "reasoning": "llm_timeout"}</o>   (timeout)
    <o>{"decision": "wait", "reasoning": "llm_error"}</o>     (other)

These strings parse cleanly through the desks' existing _parse_output() /
_validate_*_output() logic — decision != "enter" → skip, no branch change
required in the caller.

Configuration
-------------
    LOCALAI_BASE_URL   LocalAI HTTP base (default: http://localhost:8080)
"""
from __future__ import annotations

import asyncio
import json
import logging
import os

import aiohttp

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _base_url() -> str:
    return os.environ.get("LOCALAI_BASE_URL", "http://localhost:8080").rstrip("/")


def _wait_sentinel(reason: str) -> str:
    """Return a synthesised agent-response string that decodes as wait."""
    body = json.dumps({"decision": "wait", "reasoning": reason})
    return f"<o>{body}</o>"


# ---------------------------------------------------------------------------
# Queue
# ---------------------------------------------------------------------------

class LLMQueue:
    """
    Async gate that serialises LocalAI calls.

    Parameters
    ----------
    max_concurrent:
        Maximum number of in-flight LocalAI requests at once.  The intended
        value is 1 — LocalAI queues internally too, but explicit serialisation
        here avoids compound timeouts and makes depth observable.
    """

    def __init__(self, max_concurrent: int = 1) -> None:
        self._sem = asyncio.Semaphore(max_concurrent)
        # Counter of tasks waiting or in-flight; no lock needed — asyncio
        # is single-threaded and increments/decrements are not interleaved
        # with await points.
        self._depth: int = 0

    async def submit(
        self,
        agent_name: str,
        message: str,
        timeout_s: float,
    ) -> str:
        """
        Submit one LocalAI request and return the raw content string.

        Blocks until a slot is available (max_concurrent).  Queue depth is
        logged on every call; a warning is emitted when depth exceeds 3.

        Parameters
        ----------
        agent_name:
            LocalAI model name, e.g. "fast-desk-gemma".
        message:
            User message sent in the chat completions payload.
        timeout_s:
            Total HTTP timeout in seconds for this request.

        Returns
        -------
        str
            Raw content string from LocalAI (may contain <o>…</o> block), or
            a synthesised wait-sentinel on timeout / error.
        """
        self._depth += 1
        depth = self._depth

        if depth > 3:
            logger.warning(
                "[llm_queue] depth=%d (>3) agent=%s — queue is backing up",
                depth, agent_name,
            )
        else:
            logger.debug("[llm_queue] depth=%d agent=%s", depth, agent_name)

        try:
            async with self._sem:
                return await self._call(agent_name, message, timeout_s)
        finally:
            self._depth -= 1

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    async def _call(
        self,
        agent_name: str,
        message: str,
        timeout_s: float,
    ) -> str:
        """Execute the HTTP POST to LocalAI and return content or sentinel."""
        url = f"{_base_url()}/v1/chat/completions"
        payload = {
            "model": agent_name,
            "messages": [{"role": "user", "content": message}],
        }

        try:
            async with aiohttp.ClientSession() as session:
                async with session.post(
                    url,
                    json=payload,
                    timeout=aiohttp.ClientTimeout(total=timeout_s),
                ) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        logger.warning(
                            "[llm_queue] HTTP %d for agent=%s: %s",
                            resp.status, agent_name, body[:200],
                        )
                        return _wait_sentinel("llm_error")
                    data = await resp.json(content_type=None)

        except asyncio.TimeoutError:
            logger.warning(
                "[llm_queue] Timeout after %.0fs for agent=%s",
                timeout_s, agent_name,
            )
            return _wait_sentinel("llm_timeout")

        except aiohttp.ClientError as exc:
            logger.warning(
                "[llm_queue] Request failed for agent=%s: %s",
                agent_name, exc,
            )
            return _wait_sentinel("llm_error")

        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            logger.warning(
                "[llm_queue] Unexpected response shape for agent=%s: %s — %s",
                agent_name, exc, str(data)[:200],
            )
            return _wait_sentinel("llm_error")


# ---------------------------------------------------------------------------
# Module-level singleton — import and use directly
# ---------------------------------------------------------------------------

llm_queue = LLMQueue(max_concurrent=1)
