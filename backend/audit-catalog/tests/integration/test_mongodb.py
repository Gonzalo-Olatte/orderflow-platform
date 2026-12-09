import pytest
from pymongo.errors import DuplicateKeyError


def test_server_answers_ping(mongo_client):
    assert mongo_client.admin.command("ping")["ok"] == 1


def test_unique_event_id_index_rejects_duplicates(test_db):
    """El índice único en el que se apoya el consumo idempotente de eventos."""
    events = test_db["audit_events"]
    events.create_index("event_id", unique=True)
    events.insert_one({"event_id": "evt-1", "type": "OrderCreated"})
    with pytest.raises(DuplicateKeyError):
        events.insert_one({"event_id": "evt-1", "type": "OrderCreated"})
    assert events.count_documents({}) == 1
