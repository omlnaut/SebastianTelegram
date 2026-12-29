# pyright: standard
from .client import Update


def to_model(raw_input: dict) -> list[Update]:
    return [_to_update(raw_result) for raw_result in raw_input["result"]]


def _to_update(raw_result: dict) -> Update:
    msg = raw_result["message"]
    return Update(
        update_id=raw_result["update_id"],
        chat_id=msg["chat"]["id"],
        message_id=msg["message_id"],
        text=msg["text"],
    )
