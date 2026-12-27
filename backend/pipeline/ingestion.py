"""Defensive JSONL parser, DLQ quarantine, city x script language router,
and address hygiene evaluator (inspects courier_remark + pincode format/serviceability).
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

from backend.core.pii_vault import PIIVault
from backend.domain.models import (
    AddressHygieneResult,
    DLQEntry,
    NormalizedNDREvent,
)

KNOWN_REASON_CODES = frozenset(
    {
        "CUSTOMER_NOT_REACHABLE",
        "ADDRESS_ISSUE",
        "FUTURE_DELIVERY_REQUESTED",
        "CUSTOMER_REFUSED",
        "COD_NOT_READY",
    }
)

REQUIRED_TOP_LEVEL_KEYS = frozenset(
    {
        "ndr_id",
        "awb",
        "brand",
        "reason_code",
        "courier_remark",
        "attempt_no",
        "attempted_at",
        "payment_mode",
        "cod_amount",
        "customer",
        "address",
        "items",
    }
)

CITY_PINCODE_PREFIX: dict[str, str] = {
    "Bengaluru": "560",
    "Chennai": "600",
    "Coimbatore": "641",
    "Delhi": "110",
    "Gurugram": "122",
    "Hyderabad": "500",
    "Jaipur": "302",
    "Lucknow": "226",
    "Mumbai": "400",
    "Patna": "800",
    "Pune": "411",
}

# City -> (effective_language, effective_script, confirm_language_preference)
CITY_LANGUAGE_FALLBACK: dict[str, tuple[str, str, bool]] = {
    "Chennai": ("ta", "tamil", False),
    "Coimbatore": ("ta", "tamil", False),
    "Delhi": ("hinglish", "latin", True),
    "Gurugram": ("hi", "devanagari", True),
    "Lucknow": ("hi", "devanagari", True),
    "Patna": ("hi", "devanagari", False),
    "Jaipur": ("hi", "devanagari", False),
    "Mumbai": ("hinglish", "latin", True),
    "Pune": ("en", "latin", True),
    "Bengaluru": ("en", "latin", False),
    "Hyderabad": ("en", "latin", False),
}

DEFAULT_PINCODE_DIGIT_RE = re.compile(r"^[1-9][0-9]{5}$")
HOUSE_NUMBER_RE = re.compile(
    r"^\s*(?:\d+[A-Za-z/-]*|(?:flat|h\.?\s*no\.?|house|plot|bldg|building|apt|shop|b-?\d+|a-?\d+)\b)",
    re.IGNORECASE,
)
LANDMARK_RE = re.compile(
    r"\b(?:near|opp\.?|opposite|behind|beside|landmark|atm|temple|school|mall|fresh|park|station|hospital)\b",
    re.IGNORECASE,
)
GENERIC_STREET_RE = re.compile(
    r"^(?:near\s+\w+|main\s+road|station\s+road|sector\s+\d+|gandhi\s+nagar|civil\s+lines|mg\s+road|anna\s+salai)\s*$",
    re.IGNORECASE,
)


def route_language(preferred_language: str | None, city: str) -> dict[str, Any]:
    declared = (preferred_language or "").strip().lower() or None
    if declared == "ta":
        return {
            "effective_language": "ta",
            "effective_script": "tamil",
            "language_source": "tms_declared",
            "confirm_language_preference": False,
        }
    if declared == "en":
        return {
            "effective_language": "en",
            "effective_script": "latin",
            "language_source": "tms_declared",
            "confirm_language_preference": False,
        }
    if declared == "hi":
        confirm_pref = city in {"Delhi", "Gurugram", "Mumbai", "Lucknow"}
        return {
            "effective_language": "hi",
            "effective_script": "devanagari",
            "language_source": "tms_declared",
            "confirm_language_preference": confirm_pref,
        }
    lang, script, confirm_pref = CITY_LANGUAGE_FALLBACK.get(city, ("en", "latin", True))
    return {
        "effective_language": lang,
        "effective_script": script,
        "language_source": "city_fallback",
        "confirm_language_preference": confirm_pref,
    }


def evaluate_address_hygiene(
    *,
    reason_code: str,
    courier_remark: str,
    line1: str,
    city: str,
    pincode: str,
    pincode_serviceable: bool | None = None,
) -> AddressHygieneResult:
    """Inspect courier_remark + structural checks + pincode format/serviceability.

    Never relies solely on numeric prefix regexes on line1 because seed ADDRESS_ISSUE
    records all start with digits.
    """
    flags: list[str] = []
    remark_l = (courier_remark or "").strip().lower()
    line1_s = (line1 or "").strip()
    pin_s = str(pincode or "").strip()

    if "house number" in remark_l or "incomplete" in remark_l:
        flags.append("NEEDS_HOUSE_NUMBER")
    if "landmark" in remark_l or "could not locate" in remark_l or "cannot locate" in remark_l:
        flags.append("NEEDS_LANDMARK")
    if "pincode mismatch" in remark_l or "pin mismatch" in remark_l:
        flags.append("PINCODE_MISMATCH")

    if not line1_s or len(line1_s) < 10 or not HOUSE_NUMBER_RE.search(line1_s):
        if "NEEDS_HOUSE_NUMBER" not in flags:
            flags.append("NEEDS_HOUSE_NUMBER")
    if GENERIC_STREET_RE.match(line1_s):
        flags.append("GENERIC_STREET_STRING")
    if reason_code == "ADDRESS_ISSUE" and not LANDMARK_RE.search(line1_s):
        if "NEEDS_LANDMARK" not in flags:
            flags.append("NEEDS_LANDMARK")

    pin_format_valid = bool(DEFAULT_PINCODE_DIGIT_RE.match(pin_s))
    if not pin_format_valid:
        flags.append("PINCODE_INVALID_FORMAT")

    expected_prefix = CITY_PINCODE_PREFIX.get(city)
    pin_city_consistent = True
    if pin_format_valid and expected_prefix and not pin_s.startswith(expected_prefix):
        pin_city_consistent = False
        if "PINCODE_MISMATCH" not in flags:
            flags.append("PINCODE_MISMATCH")

    if pincode_serviceable is False:
        flags.append("PINCODE_UNSERVICEABLE")

    return AddressHygieneResult(
        needs_address_hygiene=bool(flags) or reason_code == "ADDRESS_ISSUE",
        flags=flags,
        pincode_format_valid=pin_format_valid,
        pincode_city_consistent=pin_city_consistent,
        pincode_serviceable=pincode_serviceable,
    )


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()


def _extract_suspected_ndr_id(raw_line: str) -> str | None:
    m = re.search(r'"ndr_id"\s*:\s*"([A-Za-z0-9_-]{3,40})"', raw_line)
    return m.group(1) if m else None


def _parse_iso_utc(ts: str) -> datetime:
    cleaned = str(ts).strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _make_dlq(
    *,
    raw_line: str,
    line_no: int | None,
    source: str,
    error: str,
    detail: str,
) -> DLQEntry:
    safe_detail = PIIVault.scrub_free_text(detail, redact_addresses=True)
    return DLQEntry(
        dlq_id=f"dlq_{uuid.uuid4().hex[:12]}",
        ingested_at=datetime.now(timezone.utc).isoformat(),
        source=source,
        line_no=line_no,
        error=error,
        detail=safe_detail,
        payload_sha256=_sha256_text(raw_line),
        suspected_ndr_id=_extract_suspected_ndr_id(raw_line),
    )


def normalize_ndr_dict(
    payload: dict[str, Any],
    *,
    vault: PIIVault,
    raw_for_hash: str | None = None,
    line_no: int | None = None,
    source: str = "jsonl_batch",
) -> tuple[NormalizedNDREvent | None, DLQEntry | None]:
    raw_text = raw_for_hash if raw_for_hash is not None else json.dumps(payload, sort_keys=True, ensure_ascii=False)
    if not isinstance(payload, dict):
        return None, _make_dlq(
            raw_line=raw_text,
            line_no=line_no,
            source=source,
            error="SCHEMA_VALIDATION_FAILED",
            detail="Record must be a JSON object.",
        )

    missing = sorted(REQUIRED_TOP_LEVEL_KEYS - payload.keys())
    if missing:
        return None, _make_dlq(
            raw_line=raw_text,
            line_no=line_no,
            source=source,
            error="SCHEMA_VALIDATION_FAILED",
            detail=f"Missing required keys: {missing}",
        )

    try:
        ndr_id = str(payload["ndr_id"]).strip()
        awb = str(payload["awb"]).strip()
        brand = str(payload["brand"]).strip()
        reason_code = str(payload["reason_code"]).strip()
        courier_remark = str(payload["courier_remark"]).strip()
        attempt_no = int(payload["attempt_no"])
        if not ndr_id or not awb or attempt_no < 1:
            raise ValueError("Invalid ndr_id, awb, or attempt_no")

        attempted_dt = _parse_iso_utc(payload["attempted_at"])
        sla_deadline_dt = attempted_dt + timedelta(minutes=30)
        payment_mode = str(payload["payment_mode"]).strip().upper()
        cod_amount = float(payload["cod_amount"])
        if cod_amount < 0:
            raise ValueError("cod_amount must be non-negative")

        customer = payload["customer"]
        address = payload["address"]
        items = payload["items"]
        if not isinstance(customer, dict) or "phone" not in customer or "name" not in customer:
            raise ValueError("customer must be object with name and phone")
        if not isinstance(address, dict) or not {"line1", "city", "pincode"}.issubset(address.keys()):
            raise ValueError("address must be object with line1, city, and pincode")
        if not isinstance(items, list) or len(items) < 1:
            raise ValueError("items must be a non-empty list")
    except (TypeError, ValueError) as exc:
        return None, _make_dlq(
            raw_line=raw_text,
            line_no=line_no,
            source=source,
            error="SCHEMA_VALIDATION_FAILED",
            detail=f"Validation error: {exc}",
        )

    warnings: list[str] = []
    if reason_code not in KNOWN_REASON_CODES:
        warnings.append(f"UNKNOWN_REASON_CODE:{reason_code}")

    tokens = vault.tokenize_customer(
        phone=str(customer["phone"]),
        full_name=str(customer["name"]),
        line1=str(address["line1"]),
        pincode=str(address["pincode"]),
    )
    city = str(address["city"]).strip()
    pincode = str(address["pincode"]).strip()
    lang_info = route_language(customer.get("preferred_language"), city)
    hygiene = evaluate_address_hygiene(
        reason_code=reason_code,
        courier_remark=courier_remark,
        line1=str(address["line1"]),
        city=city,
        pincode=pincode,
        pincode_serviceable=None,
    )

    is_sunday = attempted_dt.weekday() == 6
    if is_sunday:
        warnings.append("SUNDAY_ATTEMPTED_AT_SEED_QUIRK")

    clean_items = [
        {"sku": str(it.get("sku", "")), "name": str(it.get("name", "Item")), "qty": int(it.get("qty", 1))}
        for it in items
        if isinstance(it, dict)
    ]

    event = NormalizedNDREvent(
        ndr_key=f"{ndr_id}:{attempt_no}",
        ndr_id=ndr_id,
        awb=awb,
        brand=brand,
        reason_code=reason_code,
        courier_remark=courier_remark,
        attempt_no=attempt_no,
        attempted_at_utc=attempted_dt.isoformat(),
        sla_deadline_utc=sla_deadline_dt.isoformat(),
        payment_mode=payment_mode,
        cod_amount_inr=cod_amount,
        customer_token=tokens["customer_token"],
        address_token=tokens["address_token"],
        phone_hash=tokens["phone_hash"],
        masked_phone=tokens["masked_phone"],
        first_name_display=tokens["first_name_display"],
        declared_language=(str(customer.get("preferred_language")).strip().lower() or None)
        if customer.get("preferred_language") is not None
        else None,
        effective_language=lang_info["effective_language"],
        effective_script=lang_info["effective_script"],
        language_source=lang_info["language_source"],
        confirm_language_preference=lang_info["confirm_language_preference"],
        city=city,
        pincode_prefix_3=pincode[:3] if len(pincode) >= 3 else pincode,
        address_hygiene=hygiene,
        items=clean_items,
        source_channel=source,
        payload_sha256=_sha256_text(raw_text),
        is_sunday_attempt=is_sunday,
        warnings=warnings,
    )
    return event, None


def parse_ndr_line(
    raw_line: str | bytes,
    *,
    vault: PIIVault,
    line_no: int | None = None,
    source: str = "jsonl_batch",
) -> tuple[NormalizedNDREvent | None, DLQEntry | None]:
    if isinstance(raw_line, bytes):
        try:
            text = raw_line.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raw_fallback = raw_line.decode("latin-1", errors="replace")
            return None, _make_dlq(
                raw_line=raw_fallback,
                line_no=line_no,
                source=source,
                error="UTF8_DECODE_ERROR",
                detail=f"Invalid UTF-8 byte sequence: {exc}",
            )
    else:
        text = raw_line

    stripped = text.strip()
    if not stripped:
        return None, None

    try:
        parsed = json.loads(stripped)
    except json.JSONDecodeError as exc:
        return None, _make_dlq(
            raw_line=stripped,
            line_no=line_no,
            source=source,
            error="TRUNCATED_OR_MALFORMED_JSON",
            detail=f"{exc.msg} at col {exc.colno}",
        )

    return normalize_ndr_dict(
        parsed,
        vault=vault,
        raw_for_hash=stripped,
        line_no=line_no,
        source=source,
    )


def parse_ndr_jsonl_lines(
    lines: Iterable[str | bytes],
    *,
    vault: PIIVault,
    source: str = "jsonl_batch",
) -> tuple[list[NormalizedNDREvent], list[DLQEntry]]:
    events: list[NormalizedNDREvent] = []
    dlq: list[DLQEntry] = []
    for idx, line in enumerate(lines, start=1):
        event, err = parse_ndr_line(line, vault=vault, line_no=idx, source=source)
        if err is not None:
            dlq.append(err)
        elif event is not None:
            events.append(event)
    return events, dlq


def parse_ndr_jsonl_file(
    path: str | Path,
    *,
    vault: PIIVault,
    source: str = "jsonl_batch",
) -> tuple[list[NormalizedNDREvent], list[DLQEntry]]:
    with Path(path).open("rb") as fh:
        return parse_ndr_jsonl_lines(fh, vault=vault, source=source)
