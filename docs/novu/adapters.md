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
With either value missing, the adapters talk to Novu with the caller's key, as before. Since the
cutover of 2026-11-30 Novu's production workflows are off, so that fallback sends nothing: a
service with only one of the two set logs a warning saying so.

Upgrading a service to 0.20.0 is what moves it: with the settings already deployed, the next
deploy sends everything to the engine (in staging too, where the engine holds deliveries). Going
back means pinning 0.19.x **and** turning Novu's workflows on again
(`deploy/cutover-production.sh rollback <stamp>` in the notification-engine repo).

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
  without `providerId` that fail strict validation for the whole page. Jobs stay raw dicts. A
  connection error, timeout, 429 or 5xx is tried again, 3 attempts in all; an error status
  that is left raises `httpx.HTTPStatusError`.
- A `transactionId` reused for another workflow is refused with 409, which the SDK retries for
  up to an hour (Novu did the same). Callers use one id per workflow.
- The engine's own compatibility tests (`backend/tests/test_compat_novu_sdk.py` in the
  notification-engine repo) drive it with this SDK version; the fake here answers like Novu.
- Every adapter of a process shares one `httpx.Client` (the SDK never closes a client it is given,
  and services build an adapter per injection). A forked process builds its own, with a fresh
  lock.
