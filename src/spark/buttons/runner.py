"""The conversation manager as the buttons' :class:`~spark.buttons.clicks.Runner`.

Every call runs through the manager's own tool dispatch (the registry's decision point,
the clicker's MCP grants), for the person clicking, in the button's conversation. An
open button's document goes through ``show_document`` (the preview service under the
fetch guard), so it is kept in the clicker's file area like any document shown.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from spark.buttons.clicks import Clicker
from spark.preview import service as preview

__all__ = ["ManagerRunner"]


class ManagerRunner:
    """Buttons' access to the tools through a :class:`ConversationManager`."""

    def __init__(self, manager: Any) -> None:
        self._manager = manager

    def tools(self, clicker: Clicker, conversation_id: int) -> Mapping[str, Mapping[str, Any]]:
        found: Mapping[str, Mapping[str, Any]] = self._manager.button_tools(
            clicker.permissions, conversation_id, clicker.user_guid
        )
        return found

    def run(
        self, clicker: Clicker, conversation_id: int, tool: str, arguments: dict[str, Any]
    ) -> tuple[str, bool]:
        text, error = self._manager.run_button_call(
            tool,
            arguments,
            user_guid=clicker.user_guid,
            conversation_id=conversation_id,
            permissions=clicker.permissions,
        )
        return str(text), bool(error)

    def show(
        self, clicker: Clicker, conversation_id: int, link: str, title: str
    ) -> tuple[dict[str, Any] | None, str]:
        text, error = self.run(
            clicker, conversation_id, "show_document", {"url": link, "title": title}
        )
        card = None if error else preview.parse_card(text)
        if card is None:
            return None, text if error else "The document could not be shown."
        return asdict(card), ""
