import logging
import os
import threading
import time
import typing
from dataclasses import dataclass
from uuid import UUID

import httpx
from novu_py import Novu, TriggerEventRequestDto, BulkTriggerEventDto

logger = logging.getLogger(__name__)

#: Reply Pro's notification engine, which speaks Novu's API. With both set, every
#: call the adapters make goes to the engine with the engine's key, and none reaches
#: Novu. The names are the ones the services already deploy: the engine first
#: received copies of Novu's traffic through them.
ENGINE_URL_ENV = "NOVU_MIRROR_URL"
ENGINE_API_KEY_ENV = "NOVU_MIRROR_API_KEY"

#: The activity feed is read with its own small retry (the SDK's does not apply to it):
#: a connection error, a timeout, a 429 or a 5xx is tried again, up to FEED_ATTEMPTS.
FEED_ATTEMPTS = 3
FEED_RETRY_DELAY_S = 2.0

_http_clients: dict[int, httpx.Client] = {}
_lock = threading.Lock()


def _reset_after_fork() -> None:
    """A lock held by another thread at fork time would stay held in the child."""
    global _lock
    _lock = threading.Lock()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def _novu_transport() -> typing.Optional[httpx.BaseTransport]:
    """None: httpx chooses the transport, as it does for the SDK, proxies included.
    Tests put a fake server here."""
    return None


def engine_from_settings(
    url: typing.Optional[str] = None, api_key: typing.Optional[str] = None
) -> typing.Optional[tuple[str, str]]:
    """The engine's (URL, key); None when it is not set.

    The URL and the key come together: both from the arguments when either is given,
    else both from the environment. A pair is never mixed, so a URL passed in code
    can never receive the key the environment holds for another endpoint.
    """
    if url is not None or api_key is not None:
        url, api_key = (url or "").strip(), (api_key or "").strip()
    else:
        url = os.environ.get(ENGINE_URL_ENV, "").strip()
        api_key = os.environ.get(ENGINE_API_KEY_ENV, "").strip()
    if not (url and api_key):
        if url or api_key:
            # Novu's workflows are off since the cutover (2026-11-30): falling back
            # to Novu sends nothing, so a half-set engine is worth a loud line.
            logger.warning(
                "Only half the notification engine's settings are set (URL %s, "
                "key %s); talking to Novu instead",
                "set" if url else "missing",
                "set" if api_key else "missing",
            )
        return None
    return url.rstrip("/"), api_key


def _http_client() -> httpx.Client:
    """The process's HTTP client. The SDK never closes a client it is given, and
    services build an adapter per injection, so they all share this one. Keyed by
    process: a forked worker builds its own instead of sharing its parent's sockets."""
    pid = os.getpid()
    with _lock:
        client = _http_clients.get(pid)
        if client is None:
            # The client the SDK would build itself.
            client = httpx.Client(follow_redirects=True, transport=_novu_transport())
            _http_clients[pid] = client
        return client


def _novu_client(
    api_key: str,
    engine_url: typing.Optional[str] = None,
    engine_api_key: typing.Optional[str] = None,
) -> tuple[Novu, str]:
    """An SDK client for the engine when it is set, else for Novu; and its key."""
    engine = engine_from_settings(engine_url, engine_api_key)
    if engine is None:
        return Novu(api_key, client=_http_client()), api_key
    url, key = engine
    return Novu(key, server_url=url, client=_http_client()), key


@dataclass
class ActivityNotificationSubscriberResponseDTO:
    _id: str
    email: str
    first_name: str
    last_name: str
    phone: str


@dataclass
class ActivityNotificationTriggerResponseDto:
    type: str
    identifier: str
    variables: typing.List[dict]


@dataclass
class ActivityNotificationTemplateResponseDto:
    name: str
    triggers: typing.List[ActivityNotificationTriggerResponseDto]
    _id: str


@dataclass
class ActivityNotificationDto:
    _environment_id: str
    _organization_id: str
    transaction_id: str
    created_at: str
    channels: typing.List[str]
    subscriber: ActivityNotificationSubscriberResponseDTO
    template: ActivityNotificationTemplateResponseDto
    jobs: typing.List[dict]
    _subscriber: str


@dataclass
class NotificationResponse:
    page: int
    has_more: bool
    page_size: int
    _data: typing.List[ActivityNotificationDto]


class Notifier:
    def __init__(self, api_key, engine_url=None, engine_api_key=None):
        self.api, self._api_key = _novu_client(api_key, engine_url, engine_api_key)

    def send_notification(
        self,
        name,
        users: list[UUID],
        context: dict[str, typing.Any],
        overrides: typing.Optional[dict] = None,
        **kwargs,
    ):
        self.api.trigger(
            trigger_event_request_dto=TriggerEventRequestDto(
                workflow_id=name,  # This is the slug of the workflow name.
                to=[str(u) for u in users],
                payload=context,
                overrides=overrides if overrides else None,
            )
        )

    def send_notifications(self, dto: BulkTriggerEventDto):
        self.api.trigger_bulk(bulk_trigger_event_dto=dto)

    def get_notifications(self, page: int) -> NotificationResponse:
        """Read a page of the activity feed from its raw JSON.

        The SDK's typed models lose what the GA tracker reads: a job's ``payload``
        is a model without fields, so ``base_url`` comes back empty; and Novu's feed
        has jobs without ``providerId`` (digest, in-app), which fail strict
        validation for the whole page. So the page is fetched with the SDK's own
        client, server and key, and parsed leniently. A connection error, 429 or
        5xx is tried again (``FEED_ATTEMPTS``); an error status that is left raises
        ``httpx.HTTPStatusError``.
        """
        config = self.api.sdk_configuration
        server_url, _ = config.get_server_details()
        url = f"{server_url.rstrip('/')}/v1/notifications"
        headers = {"Authorization": f"ApiKey {self._api_key}"}
        for attempt in range(1, FEED_ATTEMPTS + 1):
            last = attempt == FEED_ATTEMPTS
            try:
                response = config.client.get(
                    url, params={"page": page}, headers=headers
                )
            except httpx.TransportError:
                if last:
                    raise
            else:
                transient = response.status_code == 429 or response.status_code >= 500
                if not transient or last:
                    response.raise_for_status()
                    return self._build_notification_response(response.json())
            time.sleep(FEED_RETRY_DELAY_S * attempt)

    @staticmethod
    def _build_notification_response(raw: dict) -> NotificationResponse:
        data = [Notifier._build_notification(item) for item in raw.get("data", [])]
        return NotificationResponse(
            page=raw.get("page", 0),
            has_more=raw.get("hasMore", False),
            page_size=raw.get("pageSize", 0),
            _data=data,
        )

    @staticmethod
    def _build_notification(item: dict) -> "ActivityNotificationDto":
        subscriber = item.get("subscriber") or {}
        template = item.get("template") or {}
        triggers = [
            ActivityNotificationTriggerResponseDto(
                type=trigger.get("type", ""),
                identifier=trigger.get("identifier", ""),
                variables=trigger.get("variables", []),
            )
            for trigger in (template.get("triggers") or [])
        ]
        return ActivityNotificationDto(
            _environment_id=item.get("_environmentId", ""),
            _organization_id=item.get("_organizationId", ""),
            transaction_id=item.get("transactionId", ""),
            created_at=item.get("createdAt", ""),
            channels=item.get("channels") or [],
            subscriber=ActivityNotificationSubscriberResponseDTO(
                _id=subscriber.get("_id", ""),
                email=subscriber.get("email", ""),
                first_name=subscriber.get("firstName", ""),
                last_name=subscriber.get("lastName", ""),
                phone=subscriber.get("phone", ""),
            ),
            template=ActivityNotificationTemplateResponseDto(
                name=template.get("name", ""),
                triggers=triggers,
                _id=template.get("_id", ""),
            ),
            # Keep jobs as raw dicts: the consumer accesses jobs[0]["status"] /
            # jobs[0]["payload"], and this avoids re-validating providerId.
            jobs=item.get("jobs") or [],
            _subscriber=item.get("_subscriberId", ""),
        )


class SubscriberManager:
    def __init__(self, api_key, engine_url=None, engine_api_key=None):
        self.api, _ = _novu_client(api_key, engine_url, engine_api_key)

    @staticmethod
    def build_collaborator_id(
        identifier: str, prefix: str = "nonusercollaborator"
    ) -> str:
        """Use this method to build a collaborator identifier"""
        if not prefix:
            raise ValueError("Prefix expected")

        return f"{prefix}:{identifier}"

    def _subscribe(
        self,
        id_: str,
        email: str,
        first_name: typing.Optional[str] = None,
        last_name: typing.Optional[str] = None,
        phone: typing.Optional[str] = None,
        **kwargs,
    ):
        self.api.subscribers.create(
            create_subscriber_request_dto={
                "subscriber_id": id_,
                "first_name": first_name,
                "last_name": last_name,
                "email": email,
                "phone": phone,
                **kwargs,
            }
        )

    def _unsubscribe(self, id_: str):
        self.api.subscribers.delete(subscriber_id=id_)

    def subscribe_collaborator(
        self,
        identifier: str,
        email: str,
        first_name: typing.Optional[str] = None,
        last_name: typing.Optional[str] = None,
        phone: typing.Optional[str] = None,
        **kwargs,
    ):
        self._subscribe(
            identifier,
            email,
            first_name=first_name,
            last_name=last_name,
            phone=phone,
            **kwargs,
        )

    def subscribe_user(
        self,
        user: UUID,
        email: str,
        first_name: typing.Optional[str] = None,
        last_name: typing.Optional[str] = None,
        phone: typing.Optional[str] = None,
        **kwargs,
    ):
        self._subscribe(
            str(user),
            email,
            first_name=first_name,
            last_name=last_name,
            phone=phone,
            **kwargs,
        )

    def unsubscribe_collaborator(self, identifier: str):
        self._unsubscribe(identifier)

    def unsubscribe_user(self, user: UUID):
        self._unsubscribe(str(user))
