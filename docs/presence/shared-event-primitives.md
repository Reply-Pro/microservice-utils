# Shared event primitives

This package provides generic building blocks for event-driven services: an event base class, a
JSON envelope, and Google Cloud Pub/Sub publisher and subscriber adapters. Services build their
domain events (user presence among them) on top of these. The package does not know what any
event means or which topic belongs to which domain.

## Events and the envelope (`microservice_utils/events.py`)

- `Event`: a pydantic model. Its `name` is the class name, read from the class or an instance.
  Extra fields are allowed.
- `register_event(cls)`: a decorator that adds an event class to a module-level registry, keyed
  by its `name`.
- `EventEnvelope`: the message that goes on the wire.

`EventEnvelope.create(event).to_publishable_json()` produces UTF-8 JSON bytes of this shape:

```json
{"event_type": "PaymentSubmitted", "timestamp": 1642620000, "data": {"confirmation_id": "..."}}
```

`timestamp` is the creation time in whole seconds since the epoch.

### Telemetry ids (`EVENT_ENVELOPE_IDS_ENABLED`, off by default)

With the environment variable `EVENT_ENVELOPE_IDS_ENABLED` set to `1`, `true`, `yes` or `on`
(read on every `create`), `EventEnvelope.create(event, correlation_id=None)` adds three fields
after `data`:

| Field | Type | Value |
| --- | --- | --- |
| `event_id` | string | a fresh uuid4 for every envelope |
| `timestamp_ms` | integer | the creation time in milliseconds since the epoch |
| `correlation_id` | string | the `correlation_id` argument, else the context's correlation id; left out when neither is set |

`timestamp` stays an integer in whole seconds and equals `timestamp_ms // 1000`. With the flag
off, the three fields are not written and the `correlation_id` argument is ignored, so the bytes
are exactly the format above.

An envelope never serialises these fields as `null`: a field that is not set is left out, so
reading an old message and publishing it again does not add them. `from_published_json` keeps
the three fields when they arrive with the right type and drops them otherwise. An empty or
blank id counts as no id everywhere: `create` falls back to the context, parsing drops it and
`correlation_from` skips it. Releases
up to 0.21.1 drop them silently and still read `event_type`, `timestamp` and `data`, so
publishers can turn the flag on before every consumer has upgraded.

The correlation id is held in a context variable, so it follows threads that copy the context
and asyncio tasks:

- `correlation_context(cid)`: a context manager; envelopes created inside carry `cid`.
- `get_correlation_id()`, `set_correlation_id(cid)` (returns a token) and
  `reset_correlation_id(token)`: the same without a `with` block, for middleware.
- `correlation_from(envelope)`: wrap the handling of a received envelope in it, and the events
  published while handling it carry its `correlation_id`, or its `event_id` when it has no
  `correlation_id` (it started the chain). An envelope with neither, from a publisher without
  the flag, leaves the current correlation id as it was.

```python
envelope = EventEnvelope.from_published_json(message.data)
with correlation_from(envelope):
    for handler in EVENT_HANDLERS.get(envelope.event_type, []):
        handler(envelope.data)  # envelopes created here share the correlation id
```

The package has no tracing helper that reads these ids: `cloud_logging.generate_trace_id()`
only makes a new ULID. A service that wants the id in its logs reads `get_correlation_id()` in
its own log filter or formatter.

`EventEnvelope.from_published_json(message_bytes)` reads it back:

- it raises `RuntimeError` when `event_type` or `data` is missing;
- it raises `RuntimeError` when `event_type` is not in the registry, unless it is called with
  `allow_unregistered_events=True`;
- `data` comes back as a plain `Event` carrying the received fields, **not** as an instance of
  the registered class. The registry only decides whether the message is accepted. Field types
  are therefore not re-validated (a UUID arrives as a string), and a consumer that needs the
  typed model must build it from `data` itself.

A typical consumer dispatches on `event_type`:

```python
envelope = EventEnvelope.from_published_json(message.data)
for handler in EVENT_HANDLERS.get(envelope.event_type, []):
    handler(envelope.data)
```

`microservice_utils/events_v1.py` defines a different, stricter envelope (`EventEnvelopeV1`)
with its own fields. It is separate from the envelope above and is not covered here.

## Pub/Sub adapters (`microservice_utils/google_cloud/adapters/pubsub.py`)

Both adapters take the GCP project id and an optional `prepend_value`, usually the environment
name. Callers pass short, friendly names and the adapter builds the full resource name:

| Call | Friendly name | Resource name with `prepend_value="staging"` |
| --- | --- | --- |
| `Publisher.publish` | `accounts.users` | `projects/<project>/topics/staging.accounts.users` |
| `Subscriber.subscribe` | `accounts.users.billing` | `projects/<project>/subscriptions/staging.accounts.users.billing` |

Without `prepend_value` the friendly name is used as is.

`Publisher.publish(topic_name, data, **attributes)`:

- waits for Pub/Sub to accept the message and returns its message id;
- retries up to 3 attempts with exponential backoff, then raises `PublishError`;
- batches at most 250 messages per request;
- builds its Pub/Sub client on the first publish and keeps it; threads that publish first at the
  same time share the one client, and each `Publisher` builds under a lock of its own. When the
  build fails, the threads that waited for it fail with its error, and the next publish (a retry
  included) builds again. A copy or a pickle of a `Publisher` builds its own client. A process
  forked from one that built a client, or was building one, builds its own on its first publish,
  since a gRPC channel doesn't survive a fork. A fork in the middle of the build can still hang on
  locks inside google-auth or gRPC: create a worker's `Publisher` after it forks where you can. Keep
  one `Publisher` per process (a singleton in the service's container) so every publish shares it: a
  new `Publisher` per publish opens a new client each time.

`Subscriber.subscribe(subscription_name, handler, max_messages=50,
await_callbacks_on_shutdown=False, **kwargs)`:

- opens a streaming pull with flow control limited to `max_messages` outstanding messages;
- can be called several times, once per subscription; `wait_for_shutdown()` blocks on all of
  them and `shutdown()` cancels them all;
- with `await_callbacks_on_shutdown=True`, `shutdown()` waits for in-flight handlers to finish.
  The Pub/Sub default (`False`) abandons them, so a handler that acknowledges before finishing
  its work loses that message on a restart. Long-lived workers that get redeployed usually want
  it on.

## Ownership boundary

Change these in the service that owns them, not here:

- the schema of a specific event;
- what a status or any other domain value means;
- which topic or subscription a service uses, and how messages are routed between services.

Change this package only for behaviour every consumer should share: the envelope format, name
formatting, retries and subscriber lifecycle. Any such change reaches every service that
upgrades the package, so keep it backwards compatible.

## Tests

- `tests/test_events.py`: event names, envelope creation and parsing, unregistered event types,
  telemetry ids on and off, parsing across old and new releases, correlation propagation.
  The creation tests fix the clock in the event module at a fractional second to check
  both the whole-second timestamp and the optional millisecond value.
- `tests/google_cloud/test_pubsub.py`: subscriber options and shutdown.
