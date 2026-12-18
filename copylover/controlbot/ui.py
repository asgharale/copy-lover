from dataclasses import dataclass

from platforms.base import PlatformClient, PlatformError
from .models import ConversationState


@dataclass
class Ctx:
    platform: str
    client: PlatformClient
    user: object
    chat_id: str
    state: ConversationState
    msg_id: str | None = None          # the message whose button was pressed (None for typed messages)

    def show(self, text: str, buttons=None, new: bool = False) -> None:
        """Edit the current menu message in place, or send a new one (after typed input)."""
        text = text[:3900]
        target = None if new else (self.msg_id or self.state.menu_message_id or None)
        if target:
            try:
                self.client.edit_text(self.chat_id, target, text, buttons=buttons)
                self._remember(target)
                return
            except PlatformError as e:
                if "not modified" in str(e).lower():
                    self._remember(target)
                    return
        sent = self.client.send_text(self.chat_id, text, buttons=buttons)
        self._remember(sent.message_id)

    def _remember(self, message_id) -> None:
        if self.state.menu_message_id != str(message_id):
            self.state.menu_message_id = str(message_id)
            self.state.save(update_fields=["menu_message_id", "updated_at"])
