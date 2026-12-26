"""Resolve the endpoint a person chose for one conversation."""

from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class EndpointChoice:
    """A selectable, usable endpoint: its row id and display labels only."""

    endpoint_id: int
    provider: str
    model: str
    label: str


class EndpointChoiceProtocol(Protocol):
    def choose(self, endpoint_id: int) -> EndpointChoice:
        """Return the endpoint if the account may choose it and it is usable.

        Raises :class:`AgentEndpointNotSelectableError` otherwise.
        """
        ...


@dataclass(frozen=True)
class EndpointChoiceUpdate:
    """A conversation's new chosen endpoint; ``None`` follows the slot again.

    ``provider`` and ``model`` relabel the conversation at once when a choice
    is made; clearing it leaves the labels for the next run to correct.
    """

    endpoint_id: int | None
    provider: str = ""
    model: str = ""
