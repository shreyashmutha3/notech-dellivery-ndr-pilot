"""Background 50/page P3_POLL_BACKFILL worker deduplicated against webhook events."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Awaitable

from backend.integrations.tms_client import TMSClient


class NDRPoller:
    """Paginated source-of-truth feed poller running strictly on P3_POLL_BACKFILL."""

    def __init__(
        self,
        *,
        tms_client: TMSClient,
        ingest_item: Callable[[dict[str, Any], int], dict[str, bool]],
        page_size: int = 50,
        interval_seconds: float = 5.0,
    ) -> None:
        self.tms_client = tms_client
        self.ingest_item = ingest_item
        self.page_size = page_size
        self.interval_seconds = interval_seconds
        self.current_page = 1
        self.pages_fetched = 0
        self._task: asyncio.Task[None] | None = None

    async def poll_once(self, *, page_size: int | None = None, status: str = "open") -> dict[str, Any]:
        size = page_size or self.page_size
        page_data = await self.tms_client.fetch_ndr_page(page=self.current_page, page_size=size, status=status)
        raw_items = page_data.get("items")
        if raw_items is None:
            raw_items = page_data.get("events") or page_data.get("data") or []
        ingested = 0
        deduped = 0
        quarantined = 0
        for idx, item in enumerate(raw_items, start=1):
            line_no = (self.current_page - 1) * size + idx
            outcome = await asyncio.to_thread(self.ingest_item, item, line_no)
            if outcome.get("quarantined"):
                quarantined += 1
            elif outcome.get("is_new"):
                ingested += 1
            else:
                deduped += 1
            # Yield control so P0/P1 eval & reply requests are never starved by backfill writes
            await asyncio.sleep(0)

        self.pages_fetched += 1
        # Live sandbox uses next_page (null at end); mock also exposes next_page
        if "next_page" in page_data:
            next_page = page_data.get("next_page")
            has_more = next_page is not None
            self.current_page = int(next_page) if has_more else 1
        else:
            has_more = bool(page_data.get("has_more"))
            self.current_page = self.current_page + 1 if has_more else 1
        return {
            "page_fetched": self.pages_fetched,
            "ingested": ingested,
            "deduped": deduped,
            "quarantined": quarantined,
            "has_more": has_more,
            "next_page": self.current_page if has_more else None,
        }

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                await asyncio.sleep(self.interval_seconds)
            await asyncio.sleep(self.interval_seconds)

    def start(self) -> None:
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
