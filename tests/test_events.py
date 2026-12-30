import json
from datetime import date
from types import SimpleNamespace
from uuid import UUID

import pytest
from pydantic import BaseModel, ConfigDict, SerializeAsAny

from microservice_utils import events


@events.register_event
class FakePaymentInitiated(events.Event):
    pass


@events.register_event
class FakePaymentSubmitted(events.Event):
    confirmation_id: UUID
    type: str


@events.register_event
class FakeNotificationSent(events.Event):
    pass


@events.register_event
class FakeReviewPosted(events.Event):
    content: str
    date: date
    permalink: str
    rating: int
    raw_rating: str
    summary: str


@pytest.mark.parametrize(
    "event,expected_event_name",
    [
        (FakePaymentInitiated, "FakePaymentInitiated"),
        (FakeNotificationSent, "FakeNotificationSent"),
        (FakeReviewPosted, "FakeReviewPosted"),
    ],
)
def test_event(event, expected_event_name):
    assert event.name == expected_event_name


def test_event_name_on_an_instance_is_the_class_name():
    # An extra "name" field must not shadow it: the envelope and the registry
    # key on the class name.
    event = FakePaymentInitiated(name="not the event type")

    assert event.name == "FakePaymentInitiated"
    assert events.EventEnvelope.create(event).event_type == "FakePaymentInitiated"
    assert (
        events.get_registered_events()["FakePaymentInitiated"] is FakePaymentInitiated
    )


@pytest.fixture
def fixed_event_time(monkeypatch):
    monkeypatch.setattr(events, "time", SimpleNamespace(time=lambda: 1642620000.250))


def test_event_envelope(fixed_event_time):
    """This test verifies that EventEnvelope creates the correct message schema for
    publishing events as messages via Pub/Sub, etc"""
    event = FakeReviewPosted(
        content="This place is cool",
        date=date(2022, 1, 18),
        permalink="https://fakereviews.com/abc",
        rating=4,
        raw_rating="4",
        summary="Cool place",
    )

    # Create message that can be published and verify
    message = events.EventEnvelope.create(event)

    assert message.event_type == "FakeReviewPosted"
    assert message.timestamp == 1642620000
    assert message.data == event

    # Check publishable json
    # Should look something like this:
    # {"event_type": "FakeReviewPosted", "timestamp": 1642620000,
    # "data": {"content": "This place is cool", etc }}
    publishable = message.to_publishable_json()

    assert isinstance(publishable, bytes)
    assert event.model_dump_json().encode("utf-8") in publishable


def test_event_envelope_from_published_json():
    """Test reconstituting an EventEnvelope and Event from bytes"""
    raw_received_message = b"""
    {"event_type": "FakePaymentSubmitted", "timestamp": 1642620000, "data":
    {"confirmation_id": "11c6a57c-c2b5-4aca-8676-56b215da28bd", "type": "CC" }}
    """

    expected_event = FakePaymentSubmitted(
        confirmation_id="11c6a57c-c2b5-4aca-8676-56b215da28bd", type="CC"
    )

    message = events.EventEnvelope.from_published_json(raw_received_message)

    assert message.event_type == "FakePaymentSubmitted"
    assert message.timestamp == 1642620000
    assert message.data.confirmation_id == str(expected_event.confirmation_id)
    assert message.data.type == expected_event.type


@pytest.mark.parametrize(
    "payload",
    [
        b"""{"timestamp": 1642620000, "data": {"type": "Something" }}""",
        b"""{"event_type": "FakePaymentSubmitted", "timestamp": 1642620000 }""",
    ],
)
def test_event_envelope_from_published_json_invalid_schema(payload):
    with pytest.raises(RuntimeError):
        events.EventEnvelope.from_published_json(payload)


def test_event_envelope_from_published_json_unregistered_event_type():
    raw_received_message = b"""
    {"event_type": "UnregisteredEventOccurred", "timestamp": 1642620000, "data":
    {"trace_id": "11c6a57c-c2b5-4aca-8676-56b215da28bd", "status": {"sys": "ok"} }}
    """

    # By default, we expect an exception if an unregistered event is received
    with pytest.raises(RuntimeError):
        events.EventEnvelope.from_published_json(raw_received_message)

    # But we can allow unregistered events
    message = events.EventEnvelope.from_published_json(
        raw_received_message, allow_unregistered_events=True
    )

    assert message.event_type == "UnregisteredEventOccurred"
    assert message.timestamp == 1642620000

    # Schema is unknown for unregistered events so the data is a dict and nested data
    # will be dicts instead of model instances
    assert message.data.model_dump() == {
        "trace_id": "11c6a57c-c2b5-4aca-8676-56b215da28bd",
        "status": {"sys": "ok"},
    }


@pytest.mark.parametrize(
    "raw_received_message",
    [
        # Missing event type
        b"""{"timestamp": 1642620000, "data": {"status": "ok"}}""",
        # Missing data
        b"""{"timestamp": 1642620000, "event_type": "UnregisteredEventOccurred"}""",
    ],
)
def test_event_envelope_from_published_json_unregistered_event_type_bad_schema(
    raw_received_message,
):
    """Test that an exception is raised if the enveloped messaged doesn't have an
    event type"""

    with pytest.raises(RuntimeError):
        events.EventEnvelope.from_published_json(
            raw_received_message, allow_unregistered_events=True
        )


@pytest.fixture
def raw_received_message_with_null() -> bytes:
    return b"""
    {"event_type": "UnknownEvent", "timestamp": 1666663140, "data": {
    "id": "0c3e52ef-28d7-4bec-b20f-480930473f63", "status": null}}
    """


def test_event_envelope_from_published_json_unregistered_event_type_null(
    raw_received_message_with_null,
):
    """By default, pydantic.create_model will not handle null. So, by default, we'll
    set any null value to False to appease create_model"""

    message = events.EventEnvelope.from_published_json(
        raw_received_message_with_null, allow_unregistered_events=True
    )
    event = message.data

    assert isinstance(event.id, str)
    assert event.status is None


def test_event_envelope_from_published_json_unregistered_event_type_null_dont_handle(
    raw_received_message_with_null,
):
    """Allow user to specify the default pydantic.create_model functionality"""

    events.EventEnvelope.from_published_json(
        raw_received_message_with_null,
        allow_unregistered_events=True,
        handle_none_values=False,
    )


# --- Telemetry ids (EVENT_ENVELOPE_IDS_ENABLED) ---------------------------------


class OldEventEnvelope(BaseModel):
    """The envelope as released up to 0.21.1, parsed the way those versions parse.

    Services pinned to an older release (finance on 0.19.1, for one) consume what
    newer ones publish, so a new envelope has to read back through this."""

    event_type: str
    timestamp: int
    data: SerializeAsAny[events.Event]
    model_config = ConfigDict(extra="allow")

    @classmethod
    def from_published_json(cls, message: bytes) -> "OldEventEnvelope":
        event = events.Event.model_validate_json(message).model_dump()
        return cls(
            event_type=event["event_type"],
            data=event["data"],
            timestamp=event.get("timestamp"),
        )


@pytest.fixture
def ids_enabled(monkeypatch):
    monkeypatch.setenv(events.EVENT_ENVELOPE_IDS_ENV, "true")


@pytest.fixture
def ids_disabled(monkeypatch):
    monkeypatch.delenv(events.EVENT_ENVELOPE_IDS_ENV, raising=False)


def _payment() -> FakePaymentSubmitted:
    return FakePaymentSubmitted(
        confirmation_id="11c6a57c-c2b5-4aca-8676-56b215da28bd", type="CC"
    )


@pytest.mark.parametrize("value", [None, "", "0", "false", "off", "no"])
def test_ids_off_serialises_byte_identically(monkeypatch, fixed_event_time, value):
    if value is None:
        monkeypatch.delenv(events.EVENT_ENVELOPE_IDS_ENV, raising=False)
    else:
        monkeypatch.setenv(events.EVENT_ENVELOPE_IDS_ENV, value)

    with events.correlation_context("corr-1"):
        envelope = events.EventEnvelope.create(_payment(), correlation_id="corr-2")

    assert envelope.to_publishable_json() == (
        b'{"event_type":"FakePaymentSubmitted","timestamp":1642620000,'
        b'"data":{"confirmation_id":"11c6a57c-c2b5-4aca-8676-56b215da28bd",'
        b'"type":"CC"}}'
    )
    assert envelope.model_dump() == {
        "event_type": "FakePaymentSubmitted",
        "timestamp": 1642620000,
        "data": _payment().model_dump(),
    }


@pytest.mark.parametrize("value", ["1", "true", "TRUE", "yes", "on"])
def test_ids_on_adds_well_typed_fields(
    monkeypatch, ids_disabled, fixed_event_time, value
):
    monkeypatch.setenv(events.EVENT_ENVELOPE_IDS_ENV, value)

    envelope = events.EventEnvelope.create(_payment(), correlation_id="corr-1")
    published = json.loads(envelope.to_publishable_json())

    assert published["timestamp"] == 1642620000
    assert isinstance(published["timestamp"], int)
    assert published["timestamp_ms"] == 1642620000250
    assert isinstance(published["timestamp_ms"], int)
    assert published["correlation_id"] == "corr-1"
    assert UUID(published["event_id"]).version == 4
    assert published["event_id"] == envelope.event_id
    assert list(published)[:3] == ["event_type", "timestamp", "data"]


def test_ids_on_each_envelope_gets_its_own_event_id(ids_enabled):
    first = events.EventEnvelope.create(_payment())
    second = events.EventEnvelope.create(_payment())

    assert first.event_id != second.event_id


def test_ids_on_without_correlation_omits_the_key(ids_enabled):
    envelope = events.EventEnvelope.create(_payment())
    published = json.loads(envelope.to_publishable_json())

    assert envelope.correlation_id is None
    assert "correlation_id" not in published
    assert "event_id" in published and "timestamp_ms" in published


def test_old_consumer_parses_new_envelope(ids_enabled):
    published = events.EventEnvelope.create(
        _payment(), correlation_id="corr-1"
    ).to_publishable_json()

    old = OldEventEnvelope.from_published_json(published)

    assert old.event_type == "FakePaymentSubmitted"
    assert old.timestamp == json.loads(published)["timestamp"]
    assert old.data.type == "CC"


def test_new_consumer_parses_new_envelope_and_keeps_ids(ids_enabled):
    sent = events.EventEnvelope.create(_payment(), correlation_id="corr-1")

    received = events.EventEnvelope.from_published_json(sent.to_publishable_json())

    assert received.event_id == sent.event_id
    assert received.correlation_id == "corr-1"
    assert received.timestamp_ms == sent.timestamp_ms
    assert received.timestamp == sent.timestamp
    assert received.to_publishable_json() == sent.to_publishable_json()


def test_new_consumer_parses_old_envelope(ids_enabled):
    raw = (
        b'{"event_type":"FakePaymentSubmitted","timestamp":1642620000,'
        b'"data":{"confirmation_id":"11c6a57c-c2b5-4aca-8676-56b215da28bd",'
        b'"type":"CC"}}'
    )

    received = events.EventEnvelope.from_published_json(raw)

    assert received.event_id is None
    assert received.correlation_id is None
    assert received.timestamp_ms is None
    assert received.timestamp == 1642620000
    # Re-publishing an old envelope does not grow null keys.
    assert received.to_publishable_json() == raw


def test_correlation_id_comes_from_the_context(ids_enabled):
    assert events.get_correlation_id() is None

    with events.correlation_context("corr-ctx"):
        assert events.get_correlation_id() == "corr-ctx"
        from_context = events.EventEnvelope.create(_payment())
        explicit = events.EventEnvelope.create(_payment(), correlation_id="corr-arg")

    assert events.get_correlation_id() is None
    assert from_context.correlation_id == "corr-ctx"
    assert explicit.correlation_id == "corr-arg"


def test_set_and_reset_correlation_id(ids_enabled):
    token = events.set_correlation_id("corr-set")
    try:
        assert events.EventEnvelope.create(_payment()).correlation_id == "corr-set"
    finally:
        events.reset_correlation_id(token)

    assert events.get_correlation_id() is None


def test_handling_an_event_propagates_its_correlation(ids_enabled):
    root = events.EventEnvelope.create(_payment(), correlation_id="corr-root")
    received = events.EventEnvelope.from_published_json(root.to_publishable_json())

    with events.correlation_from(received):
        follow_up = events.EventEnvelope.create(_payment())

    assert follow_up.correlation_id == "corr-root"
    assert follow_up.event_id != root.event_id
    assert events.get_correlation_id() is None


def test_handling_an_uncorrelated_event_correlates_on_its_event_id(ids_enabled):
    root = events.EventEnvelope.create(_payment())

    with events.correlation_from(root):
        follow_up = events.EventEnvelope.create(_payment())

    assert follow_up.correlation_id == root.event_id


def test_handling_an_old_envelope_keeps_the_outer_correlation(ids_enabled):
    old = events.EventEnvelope.from_published_json(
        b'{"event_type":"FakePaymentSubmitted","timestamp":1,"data":{"type":"CC",'
        b'"confirmation_id":"11c6a57c-c2b5-4aca-8676-56b215da28bd"}}'
    )

    with events.correlation_context("corr-outer"):
        with events.correlation_from(old):
            assert events.get_correlation_id() == "corr-outer"


def test_malformed_ids_are_dropped_not_rejected(ids_disabled):
    raw = (
        b'{"event_type":"FakePaymentSubmitted","timestamp":1642620000,'
        b'"event_id":123,"correlation_id":{"a":1},"timestamp_ms":true,'
        b'"data":{"confirmation_id":"11c6a57c-c2b5-4aca-8676-56b215da28bd",'
        b'"type":"CC"}}'
    )

    received = events.EventEnvelope.from_published_json(raw)

    assert received.event_id is None
    assert received.correlation_id is None
    assert received.timestamp_ms is None
    assert b"event_id" not in received.to_publishable_json()


def test_serialisation_schema_keeps_the_envelope_fields():
    schema = events.EventEnvelope.model_json_schema(mode="serialization")

    assert {"event_type", "timestamp", "data"} <= set(schema["properties"])
    assert set(schema["required"]) == {"event_type", "timestamp", "data"}


def test_blank_correlation_ids_count_as_none(ids_enabled):
    with events.correlation_context("corr-ctx"):
        assert (
            events.EventEnvelope.create(_payment(), correlation_id="").correlation_id
            == "corr-ctx"
        )

    with events.correlation_context(" "):
        root = events.EventEnvelope.create(_payment(), correlation_id="")
    assert root.correlation_id is None
    assert "correlation_id" not in json.loads(root.to_publishable_json())

    received = events.EventEnvelope.from_published_json(
        root.to_publishable_json().replace(
            b'"timestamp":', b'"correlation_id":"",' b'"timestamp":', 1
        )
    )
    assert received.correlation_id is None

    with events.correlation_from(received):
        assert events.get_correlation_id() == root.event_id
