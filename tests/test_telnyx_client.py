from types import SimpleNamespace
from unittest.mock import patch

import pytest

from microservice_utils.telnyx import TelnyxAPIClient


def _mock_response(payload):
    return SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: payload,
    )


def test_fetch_detail_record_returns_payload():
    payload = {
        "data": [
            {
                "id": "rec-123",
                "call_sec": "4",
                "billed_sec": "6",
                "rate": "0.01",
                "cost": "0.06",
                "currency": "USD",
                "call_session_id": "v3:test",
                "started_at": "2025-11-12T13:24:16Z",
                "finished_at": "2025-11-12T13:24:25Z",
            }
        ]
    }

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ) as mock_request:
        client = TelnyxAPIClient("token", base_url="https://example.com/api")
        record = client.fetch_detail_record("v3:test")

    assert record is not None
    assert record.id == "rec-123"
    assert record.call_sec == 4
    mock_request.assert_called_once_with(
        "GET",
        "https://example.com/api/detail_records",
        params={
            "filter[record_type]": "sip-trunking",
            "filter[telnyx_session_id]": "v3:test",
            "page[size]": 1,
        },
        headers={"Authorization": "Bearer token"},
        timeout=10,
    )


def test_fetch_detail_record_returns_none_when_empty():
    payload = {"data": []}

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ):
        client = TelnyxAPIClient("token")
        assert client.fetch_detail_record("missing") is None


def test_fetch_recording_prefers_call_leg_id_and_parses_download(monkeypatch):
    payload = {
        "data": [
            {
                "id": "record-1",
                "status": "completed",
                "channels": "dual",
                "source": "call",
                "duration_millis": "11153",
                "download_urls": {"mp3": "https://example.com/audio.mp3"},
                "recording_started_at": "2025-11-06T15:47:39.455400Z",
                "recording_ended_at": "2025-11-06T15:47:50.608561Z",
            }
        ]
    }

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ) as mock_request:
        client = TelnyxAPIClient("token")
        recording = client.fetch_recording(call_leg_id="leg-1")

    assert recording is not None
    assert recording.download_url == "https://example.com/audio.mp3"
    mock_request.assert_called_once_with(
        "GET",
        "https://api.telnyx.com/v2/recordings",
        params={"page[size]": 1, "filter[call_leg_id]": "leg-1"},
        headers={"Authorization": "Bearer token"},
        timeout=10,
    )


def test_fetch_recording_requires_identifier():
    client = TelnyxAPIClient("token")
    with patch("microservice_utils.telnyx.client.requests.request") as mock_request:
        assert client.fetch_recording() is None
    mock_request.assert_not_called()


def test_fetch_detail_records_returns_multiple_legs_and_metadata():
    payload = {
        "data": [
            {
                "id": "cdr-1",
                "call_sec": "12",
                "billed_sec": "12",
                "rate": "0.01",
                "cost": "0.02",
                "currency": "USD",
                "telnyx_session_id": "v3:sess",
                "telnyx_leg_id": "leg-1",
                "started_at": "2026-12-09T10:00:00Z",
                "answered_at": "2026-12-09T10:00:02Z",
                "finished_at": "2026-12-09T10:00:12Z",
                "record_type": "sip-trunking",
                "cli": "+12085550100",
                "cld": "sip:agent1@sip.telnyx.com",
                "status": "normal_clearing",
            },
            {
                "id": "cdr-2",
                "call_sec": "35",
                "telnyx_session_id": "v3:sess",
                "call_leg_id": "leg-2",
                "from": "+12085550100",
                "to": "sip:agent2@sip.telnyx.com",
            },
        ],
        "meta": {"total_pages": 1},
    }

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ) as mock_request:
        client = TelnyxAPIClient("token", base_url="https://example.com/api")
        records = client.fetch_detail_records("v3:sess")

    assert len(records) == 2
    assert records[0].call_leg_id == "leg-1"
    assert records[0].answered_at == "2026-12-09T10:00:02Z"
    assert records[0].record_type == "sip-trunking"
    assert records[0].cli == "+12085550100"
    assert records[0].cld == "sip:agent1@sip.telnyx.com"
    assert records[0].status == "normal_clearing"
    assert records[0].to_attributes() == {
        "call_leg_id": "cdr-1",
        "call_session_id": "v3:sess",
        "currency": "USD",
        "started_at": "2026-12-09T10:00:00Z",
        "finished_at": "2026-12-09T10:00:12Z",
        "call_sec": 12.0,
        "billed_sec": 12.0,
        "rate": 0.01,
        "cost": 0.02,
    }
    assert records[1].call_leg_id == "leg-2"
    assert records[1].cli == "+12085550100"
    assert records[1].cld == "sip:agent2@sip.telnyx.com"
    mock_request.assert_called_once_with(
        "GET",
        "https://example.com/api/detail_records",
        params={
            "filter[telnyx_session_id]": "v3:sess",
            "page[size]": 50,
            "page[number]": 1,
            "filter[record_type]": "sip-trunking",
        },
        headers={"Authorization": "Bearer token"},
        timeout=10,
    )


def test_fetch_detail_records_filters_by_leg_and_optional_record_type():
    payload = {"data": [{"id": "cdr-2", "telnyx_leg_id": "leg-2", "call_sec": 9}]}
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ) as mock_request:
        client = TelnyxAPIClient("token")
        records = client.fetch_detail_records(
            "v3:sess", call_leg_id="leg-2", record_type=None
        )

    assert len(records) == 1 and records[0].call_leg_id == "leg-2"
    mock_request.assert_called_once_with(
        "GET",
        "https://api.telnyx.com/v2/detail_records",
        params={
            "filter[telnyx_session_id]": "v3:sess",
            "page[size]": 50,
            "page[number]": 1,
            "filter[telnyx_leg_id]": "leg-2",
        },
        headers={"Authorization": "Bearer token"},
        timeout=10,
    )


def test_fetch_detail_records_paginates_dedupes_and_skips_missing_id():
    page1 = {
        "data": [
            {"id": "cdr-1", "telnyx_leg_id": "leg-1"},
            {"id": "", "telnyx_leg_id": "bad"},
        ],
        "meta": {"total_pages": 2},
    }
    page2 = {
        "data": [
            {"id": "cdr-1", "telnyx_leg_id": "leg-1"},
            {"id": "cdr-2", "telnyx_leg_id": "leg-2"},
        ],
        "meta": {"total_pages": 2},
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[_mock_response(page1), _mock_response(page2)],
    ) as mock_request:
        records = TelnyxAPIClient("token").fetch_detail_records("v3:sess", page_size=2)

    assert [r.id for r in records] == ["cdr-1", "cdr-2"]
    assert mock_request.call_count == 2


def test_fetch_detail_records_page_failure_returns_empty():
    import requests

    page1 = {
        "data": [{"id": "cdr-1", "telnyx_leg_id": "leg-1"}],
        "meta": {"total_pages": 2},
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[_mock_response(page1), requests.RequestException("boom")],
    ):
        assert TelnyxAPIClient("token").fetch_detail_records("v3:sess") == []


def test_fetch_detail_records_respects_max_pages_and_empty_session_id():
    client = TelnyxAPIClient("token")
    with patch("microservice_utils.telnyx.client.requests.request") as mock_request:
        assert client.fetch_detail_records("   ") == []
    mock_request.assert_not_called()

    pages = [
        {
            "data": [{"id": f"cdr-{i}", "telnyx_leg_id": f"leg-{i}"}],
            "meta": {"total_pages": 5},
        }
        for i in (1, 2, 3)
    ]
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[_mock_response(p) for p in pages],
    ) as mock_request:
        records = client.fetch_detail_records("v3:sess", page_size=1, max_pages=2)

    assert [r.id for r in records] == ["cdr-1", "cdr-2"]
    assert mock_request.call_count == 2
