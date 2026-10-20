"""Deterministic test double; never an automatic fallback for a real provider."""

from collections import deque
from collections.abc import Iterable

from .base import AssistantTurn, ProviderError, ProviderRequest


class ScriptedProvider:
    def __init__(self, turns: Iterable[AssistantTurn | ProviderError]):
        self._turns = deque(turns)
        self.requests: list[ProviderRequest] = []
        self._closed = False

    async def complete(self, request: ProviderRequest) -> AssistantTurn:
        if self._closed:
            raise ProviderError("closed")
        self.requests.append(request.model_copy(deep=True))
        if not self._turns:
            raise ProviderError("script_exhausted")
        turn = self._turns.popleft()
        if isinstance(turn, ProviderError):
            raise turn
        return turn.model_copy(update={"simulated": True}, deep=True)

    async def aclose(self) -> None:
        self._closed = True
