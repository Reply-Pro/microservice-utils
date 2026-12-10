import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Optional

import requests

logger = logging.getLogger("microservice_utils.telnyx")
DEFAULT_BASE_URL = "https://api.telnyx.com/v2"


def _to_float(value: Any) -> Optional[float]:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> Optional[int]:
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _parse_dt(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    try:
        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"
        return datetime.fromisoformat(raw)
    except ValueError:
        logger.warning("[TELNYX] unable to parse datetime value: %s", raw)
        return None


@dataclass
class TelnyxDetailRecord:
    """
    Represents a Telnyx Call Detail Record (CDR) returned by the /detail_records API.

    This object contains the billing and duration information of a call leg/session,
    including the billed seconds, rate, cost, and timestamps. It is used for enriching
    a voice Action with financial and duration metadata after the call ends.
    """

    id: str
    call_sec: Optional[float]
    billed_sec: Optional[float]
    rate: Optional[float]
    cost: Optional[float]
    currency: Optional[str]
    call_session_id: Optional[str]
    started_at: Optional[str]
    finished_at: Optional[str]
    telnyx_leg_id: Optional[str] = None
    answered_at: Optional[str] = None
    record_type: Optional[str] = None
    status: Optional[str] = None

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> "TelnyxDetailRecord":
        return cls(
            id=payload.get("id"),
            call_sec=_to_float(payload.get("call_sec")),
            billed_sec=_to_float(payload.get("billed_sec")),
            rate=_to_float(payload.get("rate")),
            cost=_to_float(payload.get("cost")),
            currency=payload.get("currency"),
            call_session_id=payload.get("telnyx_session_id"),
            started_at=payload.get("started_at"),
            finished_at=payload.get("finished_at"),
            telnyx_leg_id=payload.get("telnyx_leg_id") or payload.get("call_leg_id"),
            answered_at=payload.get("answered_at"),
            record_type=payload.get("record_type"),
            status=payload.get("status"),
        )

    def to_attributes(self) -> dict[str, Any]:
        data = {
            "call_leg_id": self.id,
            "call_session_id": self.call_session_id,
            "currency": self.currency,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
        }
        if self.call_sec is not None:
            data["call_sec"] = self.call_sec
        if self.billed_sec is not None:
            data["billed_sec"] = self.billed_sec
        if self.rate is not None:
            data["rate"] = self.rate
        if self.cost is not None:
            data["cost"] = self.cost
        return data


@dataclass(frozen=True)
class TelnyxDetailRecordsResult:
    """Bounded enumeration outcome for /detail_records so callers fail closed."""

    records: list[TelnyxDetailRecord]
    complete: bool
    error: Optional[str] = None


def _extract_download_url(download_urls: dict[str, Any]) -> Optional[str]:
    for key in ("mp3", "wav", "ogg"):
        url = download_urls.get(key)
        if url:
            return url
    return None


@dataclass
class TelnyxRecordingInfo:
    """
    Represents metadata about a call recording returned
    by the Telnyx /recordings API.

    Includes basic information such as recording status,
    audio channels, recording duration,
    timestamps, and the downloadable URL for audio playback. Used to enrich a completed
    voice Action with recording information.
    """

    id: str
    status: Optional[str]
    channels: Optional[str]
    source: Optional[str]
    duration_millis: Optional[int]
    download_url: Optional[str]
    recording_started_at: Optional[datetime]
    recording_ended_at: Optional[datetime]

    @classmethod
    def from_api(cls, payload: dict[str, Any]) -> "TelnyxRecordingInfo":
        download_url = _extract_download_url(payload.get("download_urls") or {})
        return cls(
            id=payload.get("id"),
            status=payload.get("status"),
            channels=payload.get("channels"),
            source=payload.get("source"),
            duration_millis=_to_int(payload.get("duration_millis")),
            download_url=download_url,
            recording_started_at=_parse_dt(payload.get("recording_started_at")),
            recording_ended_at=_parse_dt(payload.get("recording_ended_at")),
        )


class TelnyxAPIClient:
    def __init__(
        self,
        api_key: Optional[str],
        *,
        base_url: str = DEFAULT_BASE_URL,
        timeout: int = 10,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _request(
        self, method: str, path: str, params: dict[str, Any]
    ) -> Optional[dict]:
        if not self.api_key:
            logger.warning("[TELNYX] API key is not configured")
            return None

        url = f"{self.base_url}{path}"
        headers = {"Authorization": f"Bearer {self.api_key}"}
        try:
            response = requests.request(
                method,
                url,
                params=params,
                headers=headers,
                timeout=self.timeout,
            )
            response.raise_for_status()
        except requests.RequestException as exc:
            logger.warning("[TELNYX] API request failed: %s", exc)
            return None

        try:
            return response.json()
        except ValueError as exc:
            logger.warning("[TELNYX] Invalid JSON response: %s", exc)
            return None

    def fetch_detail_record(self, call_session_id: str) -> Optional[TelnyxDetailRecord]:
        params = {
            "filter[record_type]": "sip-trunking",
            "filter[telnyx_session_id]": call_session_id,
            "page[size]": 1,
        }
        payload = self._request("GET", "/detail_records", params)
        if not payload:
            return None

        data = (payload.get("data") or [])[:1]
        if not data:
            return None

        record = TelnyxDetailRecord.from_api(data[0])
        if not record.id:
            logger.warning(
                "[TELNYX] detail_records response missing id for telnyx_session_id=%s",
                call_session_id,
            )
            return None

        return record

    def fetch_detail_records(
        self,
        call_session_id: str,
        *,
        call_leg_id: Optional[str] = None,
        record_type: str = "sip-trunking",
        page_size: int = 50,
        max_pages: int = 5,
    ) -> TelnyxDetailRecordsResult:
        """
        Fetch all Telnyx detail records for ``call_session_id`` across bounded pages.

        ``record_type`` is required by Telnyx ``/v2/detail_records`` (default
        ``sip-trunking``) and must be non-empty. ``page_size`` is capped at 50
        (Telnyx API maximum) and ``max_pages`` at 20. Results fail closed with
        ``complete=False`` on blank session IDs, HTTP/JSON errors, malformed
        pages/items, conflicting repeats of the same CDR ID
        (``conflicting_duplicate_record``), or hitting ``max_pages`` before
        ``total_pages`` completes;
        optional ``call_leg_id`` filtering is applied locally after complete
        session enumeration (matching ``record.telnyx_leg_id == call_leg_id`` or
        ``record.id == call_leg_id``) rather than via an unverified API filter.
        The additive ``telnyx_leg_id``, ``answered_at``, ``record_type``, and
        ``status`` fields on ``TelnyxDetailRecord`` are not emitted by
        ``to_attributes()``, which stays unchanged for legacy callers. Offset
        pagination without provider sort means callers (4B-svc) must still
        handle eventual consistency and retries.
        """
        if not isinstance(record_type, str) or not record_type.strip():
            raise ValueError("record_type must be a non-empty string.")
        req_record_type = record_type.strip()

        session_id = str(call_session_id or "").strip()
        if not session_id:
            return TelnyxDetailRecordsResult(
                records=[], complete=False, error="invalid_session_id"
            )

        leg_id = str(call_leg_id).strip() if call_leg_id else ""
        size = max(1, min(int(page_size), 50))
        limit_pages = max(1, min(int(max_pages), 20))
        records: list[TelnyxDetailRecord] = []
        seen: dict[str, TelnyxDetailRecord] = {}
        earlier_total_pages: Optional[int] = None

        for page in range(1, limit_pages + 1):
            params: dict[str, Any] = {
                "filter[telnyx_session_id]": session_id,
                "filter[record_type]": req_record_type,
                "page[size]": size,
                "page[number]": page,
            }

            payload = self._request("GET", "/detail_records", params)
            if not isinstance(payload, dict):
                err = "request_failed" if page == 1 else "page_request_failed"
                if page > 1:
                    logger.warning(
                        "[TELNYX] detail_records pagination failed on page=%s "
                        "for telnyx_session_id=%s",
                        page,
                        session_id,
                    )
                return TelnyxDetailRecordsResult(records=[], complete=False, error=err)

            items = payload.get("data")
            if not isinstance(items, list):
                logger.warning(
                    "[TELNYX] detail_records malformed data on page=%s "
                    "for telnyx_session_id=%s",
                    page,
                    session_id,
                )
                return TelnyxDetailRecordsResult(
                    records=[], complete=False, error="malformed_response"
                )
            meta = payload.get("meta")
            total_pages = (
                _to_int(meta.get("total_pages")) if isinstance(meta, dict) else None
            )
            if not items:
                if (
                    earlier_total_pages is not None and earlier_total_pages >= page
                ) or (total_pages is not None and total_pages > page):
                    logger.warning(
                        "[TELNYX] detail_records empty page=%s contradicted "
                        "total_pages (%s/%s) for telnyx_session_id=%s",
                        page,
                        earlier_total_pages,
                        total_pages,
                        session_id,
                    )
                    return TelnyxDetailRecordsResult(
                        records=[], complete=False, error="inconsistent_pagination"
                    )
                break

            for item in items:
                if not isinstance(item, dict):
                    logger.warning(
                        "[TELNYX] detail_records non-dict item on page=%s "
                        "for telnyx_session_id=%s",
                        page,
                        session_id,
                    )
                    return TelnyxDetailRecordsResult(
                        records=[], complete=False, error="malformed_response"
                    )
                record = TelnyxDetailRecord.from_api(item)
                if not record.id:
                    logger.warning(
                        "[TELNYX] detail_records response missing id for "
                        "telnyx_session_id=%s",
                        session_id,
                    )
                    return TelnyxDetailRecordsResult(
                        records=[], complete=False, error="malformed_response"
                    )
                existing = seen.get(record.id)
                if existing is not None:
                    if existing != record:
                        logger.warning(
                            "[TELNYX] detail_records conflicting duplicate id=%s "
                            "on page=%s for telnyx_session_id=%s",
                            record.id,
                            page,
                            session_id,
                        )
                        return TelnyxDetailRecordsResult(
                            records=[],
                            complete=False,
                            error="conflicting_duplicate_record",
                        )
                    continue
                seen[record.id] = record
                records.append(record)

            done = (
                page >= total_pages
                if total_pages is not None and total_pages > 0
                else len(items) < size
            )
            if done:
                if earlier_total_pages is not None and page < earlier_total_pages:
                    logger.warning(
                        "[TELNYX] detail_records page=%s terminated early before "
                        "earlier_total_pages=%s (total_pages=%s) for "
                        "telnyx_session_id=%s",
                        page,
                        earlier_total_pages,
                        total_pages,
                        session_id,
                    )
                    return TelnyxDetailRecordsResult(
                        records=[], complete=False, error="inconsistent_pagination"
                    )
                break
            if page == limit_pages:
                logger.warning(
                    "[TELNYX] detail_records reached max_pages=%s for "
                    "telnyx_session_id=%s",
                    limit_pages,
                    session_id,
                )
                return TelnyxDetailRecordsResult(
                    records=[], complete=False, error="max_pages_reached"
                )
            if total_pages is not None and total_pages > 0:
                earlier_total_pages = max(earlier_total_pages or 0, total_pages)

        if leg_id:
            records = [
                r for r in records if r.telnyx_leg_id == leg_id or r.id == leg_id
            ]
        return TelnyxDetailRecordsResult(records=records, complete=True, error=None)

    def fetch_recording(
        self,
        *,
        call_leg_id: Optional[str] = None,
        call_session_id: Optional[str] = None,
    ) -> Optional[TelnyxRecordingInfo]:
        if not call_leg_id and not call_session_id:
            return None

        params: dict[str, Any] = {"page[size]": 1}
        if call_leg_id:
            params["filter[call_leg_id]"] = call_leg_id
        if call_session_id:
            params["filter[call_session_id]"] = call_session_id

        payload = self._request("GET", "/recordings", params)
        if not payload:
            return None

        data = (payload.get("data") or [])[:1]
        if not data:
            return None

        record = TelnyxRecordingInfo.from_api(data[0])
        if not record.id:
            return None

        return record
