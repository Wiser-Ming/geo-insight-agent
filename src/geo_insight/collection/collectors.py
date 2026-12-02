from collections.abc import Callable
from typing import Protocol

from geo_insight.agent.tools import AttemptTicket
from geo_insight.collection.doubao_page import BrowserResponse, DoubaoPageAdapter, validate_conditions
from geo_insight.collection.planning import CollectionSlot, SamplingProfile


class ObservationCollector(Protocol):
    source_type: str

    async def collect(self, slot: CollectionSlot, ticket: AttemptTicket,
                      before_submit: Callable[[str | None], None], after_submit: Callable[[str], None]) -> BrowserResponse: ...

    async def reconcile(self, slot: CollectionSlot, private_session: str, timeout: float) -> BrowserResponse: ...


class AuthorizedBrowserCollector:
    def __init__(self, adapter: DoubaoPageAdapter, profile: SamplingProfile, source_type: str,
                 *, screenshot: bool = False) -> None:
        if source_type not in {"consumer_web", "fixture"}:
            raise ValueError("Invalid browser source")
        self.adapter = adapter
        self.profile = profile
        self.source_type = source_type
        self.screenshot = screenshot

    async def collect(self, slot, ticket, before_submit, after_submit):
        return await self.adapter.collect(slot.prompt, before_submit=before_submit, after_submit=after_submit,
                                          timeout=ticket.timeout, screenshot=self.screenshot, expected_mode=self.profile.mode,
                                          expected_model=self.profile.model, expected_search=self.profile.search_setting)

    async def reconcile(self, slot, private_session, timeout):
        result = await self.adapter.reconcile(private_session, slot.prompt, timeout=timeout, screenshot=self.screenshot)
        validate_conditions((result.mode, result.model, result.search_setting),
                            (self.profile.mode, self.profile.model, self.profile.search_setting))
        return result
