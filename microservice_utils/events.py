import contextlib
import contextvars
import logging
import os
import time
import typing
import uuid

from pydantic import (
    ConfigDict,
    BaseModel,
    SerializeAsAny,
    SerializerFunctionWrapHandler,
    model_serializer,
)

from microservice_utils.common import ClassName

logger = logging.getLogger("django")

# Used by EventEnvelope
EventRegistry = typing.Dict[str, typing.Type["Event"]]
_event_registry: EventRegistry = {}

# Telemetry ids in the envelope (event_id, correlation_id, timestamp_ms) are written
# only while this is truthy. Off, an envelope serialises exactly as it always has.
EVENT_ENVELOPE_IDS_ENV = "EVENT_ENVELOPE_IDS_ENABLED"
_TRUTHY = frozenset({"1", "true", "yes", "on"})

# Envelope fields left out of the serialised message while they are None, so an
# envelope without them stays byte-identical to the pre-ids format.
_ID_FIELD_TYPES = {"event_id": str, "correlation_id": str, "timestamp_ms": int}
_OPTIONAL_ID_FIELDS = tuple(_ID_FIELD_TYPES)

_correlation_id: contextvars.ContextVar[typing.Optional[str]] = contextvars.ContextVar(
    "microservice_utils_correlation_id", default=None
)


def _usable_id(value: typing.Any) -> typing.Optional[str]:
    """value when it is a non-blank string, else None: an empty id is no id at
    every boundary (create, parse and correlation_from)."""
    return value if isinstance(value, str) and value.strip() else None


def envelope_ids_enabled() -> bool:
    """Whether EventEnvelope.create writes telemetry ids, read on every call."""
    return os.environ.get(EVENT_ENVELOPE_IDS_ENV, "").strip().lower() in _TRUTHY


def get_correlation_id() -> typing.Optional[str]:
    """The correlation id of the work in progress, None when none is set."""
    return _correlation_id.get()


def set_correlation_id(correlation_id: typing.Optional[str]) -> contextvars.Token:
    """Set the correlation id for this context. Pass the token to
    reset_correlation_id when the work is done."""
    return _correlation_id.set(correlation_id)


def reset_correlation_id(token: contextvars.Token) -> None:
    _correlation_id.reset(token)


@contextlib.contextmanager
def correlation_context(
    correlation_id: typing.Optional[str],
) -> typing.Iterator[typing.Optional[str]]:
    """Envelopes created inside the block carry correlation_id unless create is
    given one."""
    token = set_correlation_id(correlation_id)
    try:
        yield correlation_id
    finally:
        reset_correlation_id(token)


class Event(BaseModel):
    model_config = ConfigDict(extra="allow")

    name: typing.ClassVar[str] = ClassName()


class EventEnvelope(BaseModel):
    """Use this class to publish events via messaging (e.g. Pub/Sub)"""

    event_type: str
    timestamp: int
    data: SerializeAsAny[Event]
    # Telemetry ids, written only with EVENT_ENVELOPE_IDS_ENABLED on and left out
    # of the serialised message while None.
    event_id: typing.Optional[str] = None
    correlation_id: typing.Optional[str] = None
    timestamp_ms: typing.Optional[int] = None
    model_config = ConfigDict(extra="allow")

    @model_serializer(mode="wrap")
    # No return annotation: pydantic would build the serialisation JSON schema
    # from it and lose the declared fields.
    def _omit_unset_ids(self, handler: SerializerFunctionWrapHandler):
        serialised = handler(self)
        for field in _OPTIONAL_ID_FIELDS:
            if field in serialised and serialised[field] is None:
                del serialised[field]
        return serialised

    @classmethod
    def create(
        cls, event: Event, correlation_id: typing.Optional[str] = None
    ) -> "EventEnvelope":
        """Wrap event for publishing.

        With EVENT_ENVELOPE_IDS_ENABLED on, the envelope also gets a fresh uuid4
        event_id, the creation time in epoch milliseconds (timestamp_ms) and a
        correlation_id: the one passed here, else the context's (see
        correlation_context and correlation_from), else none. Off, all three are
        left out and correlation_id is ignored. timestamp stays whole seconds.
        """
        if not envelope_ids_enabled():
            return cls(
                event_type=event.name,
                timestamp=int(time.time()),
                data=event,
            )

        now_ms = int(time.time() * 1000)
        return cls(
            event_type=event.name,
            timestamp=now_ms // 1000,
            data=event,
            event_id=str(uuid.uuid4()),
            correlation_id=(
                _usable_id(correlation_id) or _usable_id(get_correlation_id())
            ),
            timestamp_ms=now_ms,
        )

    @classmethod
    def from_published_json(
        cls,
        message: bytes,
        allow_unregistered_events: bool = False,
        **kwargs: typing.Any,
    ) -> "EventEnvelope":
        """Instantiate EventEnvelope from a received message (e.g. from Pub/Sub).
        This facilitates using Event instances in worker handler registries e.g.:

        event_envelope = EventEnvelope.from_published_json(message.data)

        EVENT_HANDLERS = {
            events.PaymentSubmitted: [handle_payment_submitted],
        }

        handlers = EVENT_HANDLERS.get(event_envelope.event_type, [])

        for handler in handlers:
            handler(event_envelope.data)
        """
        event = Event.model_validate_json(message).model_dump()
        try:
            event_type = event["event_type"]
        except KeyError:
            raise RuntimeError("Message doesn't have a valid EventEnvelope schema")

        try:
            data = event["data"]
        except KeyError:
            raise RuntimeError("Message doesn't have a valid EventEnvelope schema")

        if event_type not in get_registered_events() and not allow_unregistered_events:
            raise RuntimeError(
                f"Received message with unknown event type {event_type!r}"
            )

        # Carry the telemetry ids over when they are well formed. Anything else is
        # dropped, as every field beyond event_type, timestamp and data always was,
        # so a stray key of the same name from some publisher never fails a parse.
        ids = {
            field: event[field]
            for field, expected in _ID_FIELD_TYPES.items()
            if type(event.get(field)) is expected
            and (expected is not str or _usable_id(event[field]))
        }

        return cls(
            event_type=event_type,
            data=data,
            timestamp=event.get("timestamp"),
            **ids,
        )

    def to_publishable_json(self) -> bytes:
        return self.model_dump_json().encode("utf-8")


@contextlib.contextmanager
def correlation_from(
    envelope: EventEnvelope,
) -> typing.Iterator[typing.Optional[str]]:
    """Handle a received envelope inside this block: envelopes created in it carry
    the received envelope's correlation_id, or its event_id when it starts a chain.
    An envelope with neither (one from a publisher without ids) leaves the
    context's correlation id as it was."""
    correlation_id = _usable_id(envelope.correlation_id) or _usable_id(
        envelope.event_id
    )
    if correlation_id is None:
        yield get_correlation_id()
        return

    with correlation_context(correlation_id):
        yield correlation_id


def register_event(event: typing.Type[Event]):
    logger.debug("Registered event %s", event)
    _event_registry[event.name] = event

    return event


def get_registered_events() -> EventRegistry:
    return _event_registry
