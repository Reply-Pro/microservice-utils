# Novu adapters and the notification engine

`microservice_utils/novu/adapters.py` wraps the Novu SDK (`novu-py`, pinned in the `novu` extra)
for our services: `Notifier` sends notifications and reads the activity feed, and
`SubscriberManager` creates and deletes subscribers. Both take the Novu API key; callers pass it.

Reply Pro's notification engine speaks Novu's API, so the same SDK talks to either.

## Choosing the server

Set both environment variables in the service and every call goes to the engine:

- `NOVU_MIRROR_URL`: the engine's base URL, for example `https://notifications.example.com`.
- `NOVU_MIRROR_API_KEY`: the engine's key for the service's environment, sent as
  `Authorization: ApiKey <key>`.

With both set, the Novu key the caller passes is not used and **no request reaches Novu**:
triggers, bulk triggers, cancels, subscriber writes and the activity feed all go to the engine.
With either value missing, the adapters talk to Novu with the caller's key, as before.

The names are historical: from 2026-11-17 the engine received a copy of every write Novu accepted
through these same variables (the "mirror", removed in 0.20.0). They were kept so that the
services' deployed configuration switches them to the engine with no infrastructure change.

`Notifier(api_key, engine_url=..., engine_api_key=...)` and the same arguments on
`SubscriberManager` replace the environment: when either argument is given, both come from the
arguments, so a URL set in code is never paired with the key the environment holds. With one of
them missing, the adapters talk to Novu.

## Behaviour that callers rely on

- The caller gets the server's answer, errors included (`novu_py.models.NovuError` for a refused
  call). The SDK's default retries stay as they were: a connection error, 408, 409, 429 or 5xx is
  retried with backoff for up to an hour. A caller in a request path passes its own `retries` and
  `timeout_ms` (omnichannel's `send_to_address` does).
- `Notifier.get_notifications(page)` reads `GET /v1/notifications` from its raw JSON, with the
  SDK's client, server and key. The SDK's typed models would drop each job's `payload` (its model
  has no fields), which the GA "sent" tracker reads for `base_url`, and Novu's feed has jobs
  without `providerId` that fail strict validation for the whole page. Jobs stay raw dicts. An
  error status raises `httpx.HTTPStatusError`.
- Every adapter of a process shares one `httpx.Client` (the SDK never closes a client it is given,
  and services build an adapter per injection). A forked process builds its own.
