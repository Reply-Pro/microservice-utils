"""The Novu adapters with the notification engine set: every call goes to the engine,
none to Novu. Without the engine's settings they talk to Novu, as before."""

import json

import httpx
import pytest
from novu_py import BulkTriggerEventDto, TriggerEventRequestDto
from novu_py.models import NovuError

from microservice_utils.novu import adapters
from microservice_utils.novu.adapters import Notifier, SubscriberManager
from tests.novu.fakes import FakeNovu

ENGINE_URL = "https://engine.test"
NOVU_HOST = "api.novu.co"


@pytest.fixture
def server(monkeypatch):
    """Answers for Novu and for the engine alike: they speak the same API. Tests tell
    them apart by the host each request went to."""
    fake = FakeNovu()
    monkeypatch.setattr(
        adapters, "_novu_transport", lambda: httpx.MockTransport(fake.handle)
    )
    monkeypatch.setattr(adapters, "_http_clients", {})
    return fake


@pytest.fixture
def engine_settings(monkeypatch):
    monkeypatch.setenv(adapters.ENGINE_URL_ENV, ENGINE_URL)
    monkeypatch.setenv(adapters.ENGINE_API_KEY_ENV, "engine-key")


@pytest.fixture
def no_engine_settings(monkeypatch):
    monkeypatch.delenv(adapters.ENGINE_URL_ENV, raising=False)
    monkeypatch.delenv(adapters.ENGINE_API_KEY_ENV, raising=False)


def hosts(server):
    return [r.url.host for r in server.requests]


def feed_item(**job):
    """One activity-feed entry, as the engine serves it: it passes the SDK's strict
    models, which keep a job's payload as an empty model."""
    return {
        "_id": "n1",
        "_environmentId": "env1",
        "_organizationId": "org1",
        "_subscriberId": "s1",
        "_templateId": "t1",
        "transactionId": "txn_1",
        "createdAt": "2026-12-07T12:00:00.000Z",
        "channels": ["email"],
        "subscriber": {
            "_id": "s1",
            "subscriberId": "u1",
            "email": "user@example.com",
            "firstName": "A",
            "lastName": "B",
            "phone": "",
        },
        "template": {
            "_id": "t1",
            "name": "Welcome",
            "triggers": [{"type": "event", "identifier": "welcome", "variables": []}],
        },
        "jobs": [
            {
                "_id": "j1",
                "type": "email",
                "status": "completed",
                "executionDetails": [],
                "step": {
                    "_id": "st1",
                    "active": True,
                    "filters": [],
                    "_templateId": "tpl1",
                },
                "providerId": "sendgrid",
                "payload": {"base_url": "https://results.example.com"},
                **job,
            }
        ],
    }


# --- with the engine set, nothing reaches Novu ------------------------------------


def test_a_notification_goes_to_the_engine_with_its_key_and_not_to_novu(
    server, engine_settings
):
    Notifier("novu-key").send_notification("welcome", ["u1"], {"name": "Ana"})

    [request] = server.requests
    assert request.url.host == "engine.test"
    assert request.url.path == "/v1/events/trigger"
    assert request.headers["authorization"] == "ApiKey engine-key"
    assert json.loads(request.content)["payload"] == {"name": "Ana"}


def test_a_direct_sdk_call_gets_the_engines_answer(server, engine_settings):
    """omnichannel's notifier calls self.api.trigger itself and reads the answer."""
    result = (
        Notifier("novu-key")
        .api.trigger(
            trigger_event_request_dto=TriggerEventRequestDto(
                workflow_id="welcome", to=["u1"], payload={}, transaction_id="acct:abc"
            )
        )
        .result
    )

    assert result.transaction_id == "acct:abc" and result.acknowledged is True
    assert hosts(server) == ["engine.test"]


def test_bulk_triggers_go_to_the_engine(server, engine_settings):
    Notifier("novu-key").send_notifications(
        BulkTriggerEventDto(
            events=[
                TriggerEventRequestDto(workflow_id="weekly", to=["u1"], payload={}),
                TriggerEventRequestDto(workflow_id="weekly", to=["u2"], payload={}),
            ]
        )
    )

    [request] = server.requests
    assert (request.url.host, request.url.path) == (
        "engine.test",
        "/v1/events/trigger/bulk",
    )


def test_subscribers_are_written_to_the_engine(server, engine_settings):
    manager = SubscriberManager("novu-key")
    manager.subscribe_user("5b0c0b8e-1f3e-4d4b-9a51-1c1e2b3c4d5e", "ana@example.com")
    manager.unsubscribe_collaborator("nonusercollaborator:ana@example.com")

    assert [(r.method, r.url.host) for r in server.requests] == [
        ("POST", "engine.test"),
        ("DELETE", "engine.test"),
    ]
    assert all(
        r.headers["authorization"] == "ApiKey engine-key" for r in server.requests
    )


def test_the_activity_feed_is_read_from_the_engine(server, engine_settings):
    server.feed = {"data": [feed_item()], "page": 0, "hasMore": False, "pageSize": 10}

    page = Notifier("novu-key").get_notifications(page=0)

    [request] = server.requests
    assert (request.url.host, request.url.path) == ("engine.test", "/v1/notifications")
    assert request.url.params["page"] == "0"
    assert request.headers["authorization"] == "ApiKey engine-key"
    assert page._data[0].template.triggers[0].identifier == "welcome"


def test_an_engine_refusal_reaches_the_caller(server, engine_settings):
    server.status = 401

    with pytest.raises(NovuError):
        Notifier("novu-key").send_notification("welcome", ["u1"], {})
    assert set(hosts(server)) == {"engine.test"}


def test_arguments_replace_the_environment_as_a_pair(server, engine_settings):
    Notifier(
        "novu-key", engine_url="https://other.test", engine_api_key="other-key"
    ).send_notification("welcome", ["u1"], {})

    [request] = server.requests
    assert request.url.host == "other.test"
    assert request.headers["authorization"] == "ApiKey other-key"


def test_a_url_passed_alone_is_never_paired_with_the_environments_key(
    server, engine_settings
):
    """Either argument replaces both settings; with one missing, the engine is off."""
    Notifier("novu-key", engine_url="https://other.test").send_notification(
        "welcome", ["u1"], {}
    )

    [request] = server.requests
    assert request.url.host == NOVU_HOST
    assert request.headers["authorization"] == "ApiKey novu-key"


# --- without the engine, Novu as before -------------------------------------------


def test_without_the_engine_the_adapters_talk_to_novu(server, no_engine_settings):
    Notifier("novu-key").send_notification("welcome", ["u1"], {})
    SubscriberManager("novu-key").unsubscribe_user(
        "5b0c0b8e-1f3e-4d4b-9a51-1c1e2b3c4d5e"
    )

    assert hosts(server) == [NOVU_HOST, NOVU_HOST]
    assert all(r.headers["authorization"] == "ApiKey novu-key" for r in server.requests)


# --- the activity feed keeps what the GA tracker reads -----------------------------


def test_the_feed_keeps_each_jobs_payload(server, engine_settings):
    """The tracker reads jobs[0]["payload"]["base_url"]. The SDK's typed job keeps the
    payload as a model with no fields, so the page is read from its raw JSON."""
    server.feed = {"data": [feed_item()], "page": 0, "hasMore": False, "pageSize": 10}

    item = Notifier("novu-key").get_notifications(page=0)._data[0]

    assert item.jobs[0]["status"] == "completed"
    assert item.jobs[0]["payload"] == {"base_url": "https://results.example.com"}


def test_the_feed_tolerates_jobs_without_a_provider(server, no_engine_settings):
    """Novu's feed has digest and in-app jobs without providerId, which the SDK's strict
    models refuse for the whole page."""
    item = feed_item(type="digest")
    del item["jobs"][0]["providerId"]
    server.feed = {"data": [item], "page": 0, "hasMore": True, "pageSize": 10}

    page = Notifier("novu-key").get_notifications(page=0)

    assert (page.page, page.has_more, page.page_size) == (0, True, 10)
    assert page._data[0].subscriber.email == "user@example.com"
    assert page._data[0].jobs[0]["payload"]["base_url"].startswith("https://")


def test_a_failed_feed_read_raises(server, engine_settings, monkeypatch):
    monkeypatch.setattr(adapters, "FEED_RETRY_DELAY_S", 0)
    server.status = 500

    with pytest.raises(httpx.HTTPStatusError):
        Notifier("novu-key").get_notifications(page=0)


def test_a_transient_feed_error_is_retried(server, engine_settings, monkeypatch):
    monkeypatch.setattr(adapters, "FEED_RETRY_DELAY_S", 0)
    answers = iter([503, 200])
    handle = server.handle

    def flaky(request):
        server.status = next(answers)
        return handle(request)

    monkeypatch.setattr(adapters, "_novu_transport", lambda: httpx.MockTransport(flaky))
    monkeypatch.setattr(adapters, "_http_clients", {})

    page = Notifier("novu-key").get_notifications(page=0)

    assert page.page == 0 and len(server.requests) == 2


def test_the_feed_gives_up_after_its_attempts(server, engine_settings, monkeypatch):
    monkeypatch.setattr(adapters, "FEED_RETRY_DELAY_S", 0)
    server.status = 502

    with pytest.raises(httpx.HTTPStatusError):
        Notifier("novu-key").get_notifications(page=0)
    assert len(server.requests) == adapters.FEED_ATTEMPTS


def test_a_client_error_on_the_feed_is_not_retried(server, engine_settings):
    server.status = 401

    with pytest.raises(httpx.HTTPStatusError):
        Notifier("novu-key").get_notifications(page=0)
    assert len(server.requests) == 1


@pytest.mark.parametrize(
    "env", [{"NOVU_MIRROR_URL": ENGINE_URL}, {"NOVU_MIRROR_API_KEY": "engine-key"}]
)
def test_half_an_engine_setting_is_warned_about(
    server, no_engine_settings, monkeypatch, caplog, env
):
    """Novu's workflows are off since the cutover: falling back to it sends nothing."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)

    Notifier("novu-key").send_notification("welcome", ["u1"], {})

    assert hosts(server) == [NOVU_HOST]
    assert "notification engine" in caplog.text and "half" in caplog.text


def test_no_engine_setting_at_all_is_not_warned_about(
    server, no_engine_settings, caplog
):
    Notifier("novu-key").send_notification("welcome", ["u1"], {})

    assert "notification engine" not in caplog.text
