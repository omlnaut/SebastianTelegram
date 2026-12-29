from dataclasses import dataclass


@dataclass(frozen=True)
class Update:
	update_id: int
	chat_id: int
	message_id: int
	text: str | None
