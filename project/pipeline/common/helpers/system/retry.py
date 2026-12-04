"""Bounded asynchronous retries. No task, stage or mathematical knowledge."""
import asyncio

MAX_ATTEMPTS = 4


async def backoff(attempt):
    await asyncio.sleep(min(0.25 * 2 ** (attempt - 1), 1))


async def retry(operation, *, is_retryable, on_failure, attempts=MAX_ATTEMPTS):
    """Run once per attempt; cancellation, deadlines and programming errors escape.

    The caller owns error classification and reporting. A failure callback returns
    whether backoff is useful; no nested model-call retry is performed here.
    """
    for attempt in range(1, attempts + 1):
        try:
            return await operation(attempt)
        except Exception as exc:
            retryable = is_retryable(exc)
            delay = on_failure(exc, attempt, attempt == attempts, retryable)
            if not retryable or attempt == attempts:
                raise
            if delay:
                await backoff(attempt)
