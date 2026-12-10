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


def test_legacy_detail_record_parser_preserves_session_and_to_attributes():
    payload = {
        "id": "cdr-legacy",
        "call_sec": "10",
        "billed_sec": "10",
        "rate": "0.01",
        "cost": "0.01",
        "currency": "USD",
        "call_session_id": "only-call-session-id",
        "telnyx_leg_id": "leg-legacy",
        "started_at": "2026-12-09T10:00:00Z",
        "finished_at": "2026-12-09T10:00:10Z",
        "cli": "+12085550100",
        "cld": "sip:agent1@sip.telnyx.com",
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response({"data": [payload]}),
    ):
        rec = TelnyxAPIClient("token").fetch_detail_record("sess-1")

    assert rec is not None
    assert rec.call_session_id is None
    assert rec.telnyx_leg_id == "leg-legacy"
    assert rec.to_attributes()["call_leg_id"] == "cdr-legacy"
    assert not hasattr(rec, "cli") and not hasattr(rec, "cld")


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
            },
        ],
        "meta": {"total_pages": 1},
    }

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ) as mock_request:
        client = TelnyxAPIClient("token", base_url="https://example.com/api")
        result = client.fetch_detail_records("v3:sess")

    assert result.complete is True and result.error is None
    assert len(result.records) == 2
    assert result.records[0].telnyx_leg_id == "leg-1"
    assert result.records[0].answered_at == "2026-12-09T10:00:02Z"
    assert result.records[0].record_type == "sip-trunking"
    assert result.records[0].status == "normal_clearing"
    assert result.records[0].to_attributes() == {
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
    assert result.records[1].telnyx_leg_id == "leg-2"
    mock_request.assert_called_once_with(
        "GET",
        "https://example.com/api/detail_records",
        params={
            "filter[telnyx_session_id]": "v3:sess",
            "filter[record_type]": "sip-trunking",
            "page[size]": 50,
            "page[number]": 1,
        },
        headers={"Authorization": "Bearer token"},
        timeout=10,
    )


def test_fetch_detail_records_filters_leg_locally_clamps_page_and_validates_type():
    payload = {
        "data": [
            {"id": "cdr-1", "telnyx_leg_id": "leg-1", "call_sec": 4},
            {"id": "cdr-2", "telnyx_leg_id": "leg-2", "call_sec": 9},
        ]
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response(payload),
    ) as mock_request:
        client = TelnyxAPIClient("token")
        result = client.fetch_detail_records(
            "v3:sess", call_leg_id="leg-2", page_size=250
        )

    assert result.complete is True and result.error is None
    assert len(result.records) == 1 and result.records[0].telnyx_leg_id == "leg-2"
    sent_params = mock_request.call_args.kwargs["params"]
    assert "filter[telnyx_leg_id]" not in sent_params
    assert sent_params == {
        "filter[telnyx_session_id]": "v3:sess",
        "filter[record_type]": "sip-trunking",
        "page[size]": 50,
        "page[number]": 1,
    }

    with patch("microservice_utils.telnyx.client.requests.request") as mock_request:
        for bad_type in ("", "  ", None):
            try:
                client.fetch_detail_records("v3:sess", record_type=bad_type)
                raise AssertionError("Expected ValueError for blank record_type")
            except ValueError:
                pass
    mock_request.assert_not_called()


def test_fetch_detail_records_paginates_dedupes_by_id_and_handles_empty():
    page1 = {
        "data": [{"id": "cdr-1", "telnyx_leg_id": "leg-1", "call_sec": "12"}],
        "meta": {"total_pages": 2},
    }
    page2 = {
        "data": [
            {"id": "cdr-1", "telnyx_leg_id": "leg-1", "call_sec": 12.0},
            {"id": "cdr-2", "telnyx_leg_id": "leg-2"},
        ],
        "meta": {"total_pages": 2},
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[_mock_response(page1), _mock_response(page2)],
    ) as mock_request:
        res = TelnyxAPIClient("token").fetch_detail_records(
            "v3:sess", page_size=2, max_pages=2
        )

    assert res.complete is True and res.error is None
    assert [r.id for r in res.records] == ["cdr-1", "cdr-2"]
    assert mock_request.call_count == 2

    for empty in (
        {"data": [], "meta": {"total_pages": 0}},
        {"data": [], "meta": {"total_pages": 1}},
    ):
        with patch(
            "microservice_utils.telnyx.client.requests.request",
            return_value=_mock_response(empty),
        ):
            res_empty = TelnyxAPIClient("token").fetch_detail_records("v3:sess")
        assert (
            res_empty.complete is True
            and res_empty.records == []
            and res_empty.error is None
        )


def test_fetch_detail_records_fail_closed_cases():
    import requests

    client = TelnyxAPIClient("token")
    with patch("microservice_utils.telnyx.client.requests.request") as mock_request:
        bad_sess = client.fetch_detail_records("   ")
    assert bad_sess.complete is False and bad_sess.records == []
    assert bad_sess.error == "invalid_session_id"
    mock_request.assert_not_called()

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=requests.RequestException("down"),
    ):
        p1_err = client.fetch_detail_records("v3:sess")
    assert p1_err.complete is False and p1_err.records == []
    assert p1_err.error == "request_failed"

    p1 = {
        "data": [{"id": "cdr-1", "telnyx_leg_id": "leg-1"}],
        "meta": {"total_pages": 2},
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[_mock_response(p1), requests.RequestException("boom")],
    ):
        p2_err = client.fetch_detail_records("v3:sess")
    assert p2_err.complete is False and p2_err.records == []
    assert p2_err.error == "page_request_failed"

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[
            _mock_response(p1),
            _mock_response({"data": "bad", "meta": {"total_pages": 2}}),
        ],
    ):
        mal_page = client.fetch_detail_records("v3:sess", page_size=1)
    assert mal_page.complete is False and mal_page.records == []
    assert mal_page.error == "malformed_response"

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response({"data": [{"id": "", "telnyx_leg_id": "bad"}]}),
    ):
        mal_row = client.fetch_detail_records("v3:sess")
    assert mal_row.complete is False and mal_row.records == []
    assert mal_row.error == "malformed_response"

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
        capped = client.fetch_detail_records("v3:sess", page_size=1, max_pages=2)
    assert capped.complete is False and capped.records == []
    assert capped.error == "max_pages_reached"
    assert mock_request.call_count == 2

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[
            _mock_response(p1),
            _mock_response({"data": [], "meta": {"total_pages": 2}}),
        ],
    ):
        empty_mid = client.fetch_detail_records("v3:sess", page_size=1)
    assert empty_mid.complete is False and empty_mid.records == []
    assert empty_mid.error == "inconsistent_pagination"

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        return_value=_mock_response({"data": [], "meta": {"total_pages": 2}}),
    ):
        empty_p1 = client.fetch_detail_records("v3:sess", page_size=1)
    assert empty_p1.complete is False and empty_p1.records == []
    assert empty_p1.error == "inconsistent_pagination"

    p1_three = {
        "data": [{"id": "cdr-1", "telnyx_leg_id": "leg-1"}],
        "meta": {"total_pages": 3},
    }
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[
            _mock_response(p1_three),
            _mock_response(
                {
                    "data": [{"id": "cdr-2", "telnyx_leg_id": "leg-2"}],
                    "meta": {"total_pages": 2},
                }
            ),
        ],
    ):
        shrunk = client.fetch_detail_records("v3:sess", page_size=1)
    assert shrunk.complete is False and shrunk.records == []
    assert shrunk.error == "inconsistent_pagination"

    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[
            _mock_response(p1_three),
            _mock_response({"data": [{"id": "cdr-2", "telnyx_leg_id": "leg-2"}]}),
        ],
    ):
        missing_meta = client.fetch_detail_records("v3:sess", page_size=2)
    assert missing_meta.complete is False and missing_meta.records == []
    assert missing_meta.error == "inconsistent_pagination"


def test_fetch_detail_records_rejects_conflicting_duplicate_id_across_pages():
    p1 = {
        "data": [
            {
                "id": "cdr-1",
                "telnyx_leg_id": "leg-1",
                "answered_at": "2026-12-10T10:00:10Z",
                "finished_at": "2026-12-10T10:00:40Z",
            }
        ],
        "meta": {"total_pages": 2},
    }
    for bad_repeat in (
        {
            "id": "cdr-1",
            "telnyx_leg_id": "leg-1",
            "answered_at": "2026-12-10T10:00:22Z",
            "finished_at": "2026-12-10T10:00:40Z",
        },
        {
            "id": "cdr-1",
            "telnyx_leg_id": "leg-2",
            "answered_at": "2026-12-10T10:00:10Z",
            "finished_at": "2026-12-10T10:00:40Z",
        },
    ):
        p2 = {"data": [bad_repeat], "meta": {"total_pages": 2}}
        with patch(
            "microservice_utils.telnyx.client.requests.request",
            side_effect=[_mock_response(p1), _mock_response(p2)],
        ):
            res = TelnyxAPIClient("token").fetch_detail_records("v3:sess", page_size=1)
        assert res.complete is False
        assert res.error == "conflicting_duplicate_record"
        assert res.records == []

    p2_same = {"data": [dict(p1["data"][0])], "meta": {"total_pages": 2}}
    with patch(
        "microservice_utils.telnyx.client.requests.request",
        side_effect=[_mock_response(p1), _mock_response(p2_same)],
    ):
        ok = TelnyxAPIClient("token").fetch_detail_records("v3:sess", page_size=1)
    assert ok.complete is True and ok.error is None
    assert len(ok.records) == 1 and ok.records[0].id == "cdr-1"
