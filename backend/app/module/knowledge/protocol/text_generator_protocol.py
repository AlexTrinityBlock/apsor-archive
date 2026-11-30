"""Pure contract for a chat-completion provider used by summaries and RAG."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict


class AiCompletion(BaseModel):
    """One completion plus provider metadata."""

    model_config = ConfigDict(frozen=True)

    text: str
    model: str
    usage: dict[str, int]


class TextGeneratorProtocol(Protocol):
    """Minimal text-generation surface consumed by the knowledge slice."""

    @property
    def configured(self) -> bool: ...

    @property
    def model_name(self) -> str: ...

    async def complete_text(self, system_prompt: str, user_prompt: str) -> AiCompletion: ...

    async def complete_json(self, system_prompt: str, user_prompt: str) -> AiCompletion: ...


class BriefTextGeneratorProtocol(Protocol):
    """A short, capped, minimal-reasoning completion.

    Used for per-chunk retrieval context: ``max_tokens`` is the hard output
    cap sent with the request, and the adapter asks the provider for its
    lowest reasoning setting so hidden reasoning does not consume the cap.
    An empty answer raises ``AiProviderError`` like any other completion.
    """

    @property
    def configured(self) -> bool: ...

    @property
    def model_name(self) -> str: ...

    async def complete_brief(
        self,
        system_prompt: str,
        user_prompt: str,
        *,
        max_tokens: int,
    ) -> AiCompletion: ...
