# pyright: standard

import pytest

from sebastian_telegram.telegram_client.mapping import to_model


@pytest.fixture
def raw_updates() -> dict:
    return {
        "ok": True,
        "result": [
            {
                "update_id": 550491173,
                "message": {
                    "message_id": 3,
                    "from": {
                        "id": 12345679,
                        "is_bot": False,
                        "first_name": "not",
                        "last_name": "me",
                        "username": "notme",
                        "language_code": "de",
                    },
                    "chat": {
                        "id": 123456789,
                        "first_name": "not",
                        "last_name": "me",
                        "username": "notme",
                        "type": "private",
                    },
                    "date": 1798573835,
                    "text": "Testi",
                },
            },
            {
                "update_id": 550491174,
                "message": {
                    "message_id": 4,
                    "from": {
                        "id": 123456789,
                        "is_bot": False,
                        "first_name": "not",
                        "last_name": "me",
                        "username": "notme",
                        "language_code": "de",
                    },
                    "chat": {
                        "id": 123456789,
                        "first_name": "not",
                        "last_name": "me",
                        "username": "notme",
                        "type": "private",
                    },
                    "date": 1798573846,
                    "text": "Trsti",
                },
            },
        ],
    }


def test_get_updates_maps_messages_to_the_minimal_update_model(raw_updates):
    updates = to_model(raw_updates)

    assert len(updates) == 2

    u = updates[0]
    assert u.update_id == 550491173
    assert u.chat_id == 123456789
    assert u.message_id == 3
    assert u.text == "Testi"

    u = updates[1]
    assert u.update_id == 550491174
    assert u.chat_id == 123456789
    assert u.message_id == 4
    assert u.text == "Trsti"
