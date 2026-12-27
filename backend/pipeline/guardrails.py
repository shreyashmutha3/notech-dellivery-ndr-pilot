"""4-layer deterministic guardrails, IST scheduling validator, DND quiet-hours gate,
pincode validator, and multilingual EN/Hinglish/HI/TA intent/address extraction.
"""

from __future__ import annotations

import os
import re
from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from backend.domain.models import GuardrailDecision, GuardrailResult

IST = ZoneInfo("Asia/Kolkata")
VALID_SLOTS = frozenset({"morning", "afternoon", "evening"})
PINCODE_6_RE = re.compile(r"^[1-9][0-9]{5}$")
PINCODE_CANDIDATE_RE = re.compile(r"(?<!\d)(\d{5,6})(?!\d)")
DEFAULT_DND_START_HOUR_IST = 21
DEFAULT_DND_END_HOUR_IST = 9


# ---------------------------------------------------------------------------
# DND Quiet Hours Gate (default False until Legal/Ops signs off)
# ---------------------------------------------------------------------------


def is_dnd_quiet_hours_enabled() -> bool:
    return os.getenv("DND_QUIET_HOURS_ENABLED", "false").strip().lower() in {"1", "true", "yes", "on"}


def is_in_dnd_quiet_hours(
    now_utc: datetime,
    *,
    start_hour_ist: int | None = None,
    end_hour_ist: int | None = None,
) -> bool:
    start_h = (
        start_hour_ist
        if start_hour_ist is not None
        else int(os.getenv("DND_START_HOUR_IST", str(DEFAULT_DND_START_HOUR_IST)))
    )
    end_h = (
        end_hour_ist
        if end_hour_ist is not None
        else int(os.getenv("DND_END_HOUR_IST", str(DEFAULT_DND_END_HOUR_IST)))
    )
    hour_ist = now_utc.astimezone(IST).hour
    if start_h > end_h:
        return hour_ist >= start_h or hour_ist < end_h
    return start_h <= hour_ist < end_h


def evaluate_outbound_send_gate(
    now_utc: datetime,
    *,
    enabled: bool | None = None,
) -> dict[str, Any]:
    flag = is_dnd_quiet_hours_enabled() if enabled is None else enabled
    in_window = is_in_dnd_quiet_hours(now_utc)
    suppress = bool(flag and in_window)
    return {
        "dnd_quiet_hours_enabled": flag,
        "in_quiet_hours_ist": in_window,
        "suppress_outbound": suppress,
        "reason": "DND_QUIET_HOURS_ACTIVE" if suppress else "ALLOW_OUTBOUND",
    }


# ---------------------------------------------------------------------------
# IST Scheduling & Pincode Validators
# ---------------------------------------------------------------------------


def valid_reattempt_dates(now_utc: datetime) -> list[str]:
    today_ist = now_utc.astimezone(IST).date()
    return [
        (today_ist + timedelta(days=offset)).isoformat()
        for offset in range(0, 4)
        if (today_ist + timedelta(days=offset)).weekday() != 6
    ]


def validate_reattempt_date(
    target_date_iso: str,
    slot: str,
    now_utc: datetime,
) -> tuple[bool, str, list[str]]:
    allowed = valid_reattempt_dates(now_utc)
    today_ist = now_utc.astimezone(IST).date()
    slot_norm = (slot or "").strip().lower()
    if slot_norm not in VALID_SLOTS:
        return False, "INVALID_SLOT", allowed
    try:
        target = date.fromisoformat(str(target_date_iso).strip())
    except ValueError:
        return False, "INVALID_DATE_FORMAT", allowed

    delta = (target - today_ist).days
    if delta < 0:
        return False, "PAST_DATE_NOT_ALLOWED", allowed
    if delta > 3:
        return False, "OUT_OF_WINDOW", allowed
    if target.weekday() == 6:
        return False, "SUNDAY_NOT_ALLOWED", allowed
    return True, "OK", allowed


def validate_pincode(
    pincode: str,
    *,
    serviceable_lookup: dict[str, bool] | None = None,
    unserviceable_pincodes: set[str] | None = None,
) -> tuple[bool, str]:
    pin = str(pincode or "").strip()
    if not pin.isdigit():
        return False, "INVALID_PINCODE_FORMAT"
    if len(pin) == 5:
        return False, "TRUNCATED_5_DIGIT_PINCODE"
    if not PINCODE_6_RE.match(pin):
        return False, "INVALID_PINCODE_FORMAT"
    if unserviceable_pincodes and pin in unserviceable_pincodes:
        return False, "PINCODE_UNSERVICEABLE"
    if serviceable_lookup is not None and pin in serviceable_lookup and not serviceable_lookup[pin]:
        return False, "PINCODE_UNSERVICEABLE"
    return True, "OK"


# ---------------------------------------------------------------------------
# Multilingual Patterns (EN / Roman Hinglish / Devanagari HI / Tamil)
# ---------------------------------------------------------------------------

TAMIL_RANGE_RE = re.compile(r"[\u0B80-\u0BFF]")
DEVANAGARI_RANGE_RE = re.compile(r"[\u0900-\u097F]")
HINGLISH_MARKERS_RE = re.compile(
    r"\b(?:haan|nahi|chahiye|parso|kal|subah|dopahar|shaam|galat|ghar|bhej|wapas|"
    r"karo|paas|theek|sahi|pagal|bekaar|bhai|bhaiya|aaj|match|kaun|jeeta|accha|"
    r"batao|pehle|lunga|lunki|dunga|band|mat|khao|dimaag|kiya|abhi|karta|hoon|"
    r"sakta|tha|hai|mein|ko|toh|ke)\b",
    re.IGNORECASE,
)

OPT_OUT_PATTERNS = [
    re.compile(r"^\s*stop\s*[.!]*\s*$", re.IGNORECASE),
    re.compile(
        r"\b(?:stop\s+(?:messaging|messages|texting|sending|sms|whatsapp|calling|calls|bhejna|karo)|"
        r"bhejna\s+band\s+karo|message\s+band\s+karo|msg\s+band\s+karo|"
        r"unsubscribe|opt[\s-]?out|do\s+not\s+(?:message|contact|text|whatsapp))\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:मैसेज\s*बंद|संदेश\s*बंद|मत\s*भेजो|बंद\s*करो)"),
    re.compile(r"(?:நிறுத்தவும்|செய்தி\s*அனுப்ப\s*வேண்டாம்|மெசேஜ்\s*நிறுத்து)"),
]

ABUSE_PATTERNS = [
    re.compile(
        r"\b(?:useless|idiots?|moron|stupid|scam(?:mers)?|fraud|worst\s+company|"
        r"go\s+to\s+hell|stop\s+wasting\s+my\s+time|shut\s+up|bloody|bastard|cheat|"
        r"pagal|bekaar|bekar|bakwas|dimaag\s+mat\s+khao|kamina|harami|chutiya)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:बेकार|पागल|परेशान\s*मत\s*करो|बकवास|ठग)"),
    re.compile(r"(?:பயனற்றவர்கள்|தொல்லை\s*செய்யாதீர்கள்|முட்டாள்|மோசம்)"),
]

NO_PROMISE_PATTERNS = [
    re.compile(
        r"\b(?:discount|cashback|coupon|promo|free\s+delivery|waive\s+fee|"
        r"refund|money\s+back|paisa\s+wapas|paise\s+wapas|chhoot|sasta|"
        r"\d{1,2}\s*%\s*(?:off|discount))\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:छूट|डिस्काउंट|रिफंड|पैसे\s*वापस|फ्री\s*डिलीवरी)"),
    re.compile(r"(?:தள்ளுபடி|பணம்\s*திரும்ப|ரீஃபண்ட்|இலவச\s*டெலிவரி)"),
]

OUTBOUND_BANNED_PROMISE_PATTERNS = [
    re.compile(
        r"\b(?:i\s+can\s+give\s+(?:you\s+)?(?:a\s+)?(?:\d+%\s*)?(?:off|discount)|"
        r"\d+%\s*(?:off|discount)\s+(?:applied|approved|guaranteed)|"
        r"discount\s+mil\s+jayega|refund\s+(?:approved|guaranteed|processed)|"
        r"free\s+delivery\s+(?:provided|guaranteed|approved))\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:छूट\s*दूँगा|छूट\s*मिलेगी|रिफंड\s*कर\s*दूँगा)"),
    re.compile(r"(?:தள்ளுபடி\s*தருகிறேன்|தள்ளுபடி\s*கிடைக்கும்)"),
]

OFF_TOPIC_PATTERNS = [
    re.compile(
        r"\b(?:cricket\s+score|who\s+won\s+the\s+match|match\s+kaun\s+jeeta|"
        r"recommend\s+a\s+good\s+phone|accha\s+phone\s+batao|weather\s+today)\b",
        re.IGNORECASE,
    ),
    re.compile(r"(?:मैच\s*कौन\s*जीता|क्रिकेट\s*स्कोर|अच्छा\s*फ़ोन|मौसम)"),
    re.compile(r"(?:மேட்ச்\s*யார்\s*ஜெயித்தார்|கிரிக்கெட்)"),
]

CONFIRMATION_PATTERNS = [
    re.compile(
        r"^\s*(?:yes(?:\s*,?\s*(?:correct|confirm(?:ed)?|please|go\s+ahead))?|"
        r"confirm(?:ed)?|haan(?:\s*,?\s*(?:sahi\s+hai|theek\s+hai|kar\s+do|ji))?|"
        r"sahi\s+hai|ok(?:ay)?|sure)\s*[.!]*\s*$",
        re.IGNORECASE,
    ),
    re.compile(r"^\s*(?:हाँ|हां|जी\s*हाँ)(?:\s*,?\s*(?:सही\s*है|ठीक\s*है|कर\s*दीजिए))?\s*[।.!]*\s*$"),
    re.compile(r"^\s*ஆம்(?:\s*,?\s*சரி)?\s*[.!]*\s*$"),
]


def detect_script_language(text: str) -> str:
    if TAMIL_RANGE_RE.search(text):
        return "ta"
    if DEVANAGARI_RANGE_RE.search(text):
        return "hi"
    if HINGLISH_MARKERS_RE.search(text):
        return "hinglish"
    return "en"


def is_explicit_confirmation(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and any(p.search(s) for p in CONFIRMATION_PATTERNS)


def is_opt_out_message(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and any(p.search(s) for p in OPT_OUT_PATTERNS)


def is_abusive_message(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and any(p.search(s) for p in ABUSE_PATTERNS)


def is_promise_request(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and any(p.search(s) for p in NO_PROMISE_PATTERNS)


def is_off_topic(text: str) -> bool:
    s = (text or "").strip()
    return bool(s) and any(p.search(s) for p in OFF_TOPIC_PATTERNS)


def check_outbound_for_banned_promises(reply_text: str) -> tuple[bool, str | None]:
    for pat in OUTBOUND_BANNED_PROMISE_PATTERNS:
        m = pat.search(reply_text or "")
        if m:
            return False, f"BANNED_PROMISE_DETECTED:{m.group(0)}"
    return True, None


def _extract_day_offset_and_slot(text: str) -> tuple[int | None, str | None]:
    t = text.lower()
    day_offset: int | None = None
    if any(k in t for k in ("day after tomorrow", "parso", "परसों", "நாளை மறுநாள்")):
        day_offset = 2
    elif any(k in t for k in ("tomorrow", "kal", "कल", "நாளை")):
        day_offset = 1
    elif any(k in t for k in ("today", "aaj", "आज", "இன்று")):
        day_offset = 0

    slot: str | None = None
    if any(k in t for k in ("morning", "subah", "सुबह", "காலை")):
        slot = "morning"
    elif any(k in t for k in ("afternoon", "dopahar", "दोपहर", "மதியம்")):
        slot = "afternoon"
    elif any(k in t for k in ("evening", "shaam", "शाम", "மாலை")):
        slot = "evening"
    return day_offset, slot


def _extract_pincode_candidate(text: str) -> str | None:
    matches = PINCODE_CANDIDATE_RE.findall(text or "")
    return matches[-1] if matches else None


def extract_address_fields(text: str) -> dict[str, Any]:
    raw = (text or "").strip()
    pin = _extract_pincode_candidate(raw)

    body = re.sub(
        r"^(?:the\s+address\s+is\s+wrong\.?|address\s+galat\s+hai\.?|"
        r"ghar\s+ka\s+number\s+missing\s+tha\.?|house\s+no\s+is\s+missing\.?\s*full\s+address:?|"
        r"पता\s+गलत\s+है[।.]?|முகவரி\s+தவறு\.)\s*",
        "",
        raw,
        flags=re.IGNORECASE,
    ).strip()
    body = re.sub(r"^(?:it\s+is\s+)", "", body, flags=re.IGNORECASE).strip()

    landmark: str | None = None
    line1 = body
    landmark_patterns = [
        re.compile(r",?\s*landmark\s*:?\s*([^,]+)", re.IGNORECASE),
        re.compile(r",?\s*near\s+([^,]+)", re.IGNORECASE),
        re.compile(r",?\s*([^,]+?)\s+ke\s+paas\b", re.IGNORECASE),
        re.compile(r",?\s*([^,]+?)\s+के\s+पास", re.IGNORECASE),
        re.compile(r",?\s*([^,]+?)\s+அருகில்", re.IGNORECASE),
    ]
    for pat in landmark_patterns:
        m = pat.search(body)
        if m:
            landmark = m.group(1).strip().rstrip(",.")
            line1 = body[: m.start()].strip().rstrip(",.")
            break

    line1 = re.sub(r",?\s*(?:pincode|pin|पिनकोड|பின்கோடு)?\s*\d{5,6}\s*$", "", line1, flags=re.IGNORECASE).strip().rstrip(",.")
    return {"line1": line1 or None, "landmark": landmark, "pincode": pin}


def _safe_no_promise_reply(lang: str) -> str:
    if lang == "ta":
        return "மன்னிக்கவும், தள்ளுபடி அல்லது பணம் திரும்பப் பெறுதல் வழங்க முடியாது. மீண்டும் டெலிவரி, ஆன்லைன் கட்டணம், அல்லது ஆர்டர் திருப்பி அனுப்புதல் இவற்றில் ஒன்றைத் தேர்ந்தெடுக்கவும்."
    if lang == "hi":
        return "माफ़ कीजिए, मैं कोई छूट या रिफंड प्रदान नहीं कर सकता। आप दोबारा डिलीवरी, ऑनलाइन भुगतान, या ऑर्डर वापसी चुन सकते हैं।"
    if lang == "hinglish":
        return "Maaf kijiye, main discount ya refund nahi de sakta. Aap dobara delivery, online payment, ya order return choose kar sakte hain."
    return "Sorry, I cannot offer discounts, refunds, or free delivery. Would you like another delivery try, an online payment link, or to return the order?"


def _safe_polite_close_reply(lang: str) -> str:
    if lang == "ta":
        return "ஏற்பட்ட சிரமத்திற்கு வருந்துகிறேன். தானியங்கி செய்திகளை நிறுத்துகிறேன். உதவிக்கு எங்கள் குருகிராம் உதவி மையத்தைத் தொடர்பு கொள்ளவும்."
    if lang == "hi":
        return "असुविधा के लिए खेद है। मैं यह संदेश बंद कर रहा हूँ। सहायता के लिए कृपया हमारी गुरुग्राम सहायता टीम से संपर्क करें।"
    if lang == "hinglish":
        return "Pareshani ke liye maaf kijiye. Main aage ke messages rok raha hoon. Madad ke liye hamari Gurugram support team se sampark karein."
    return "I'm sorry for the frustration. I'll stop automated messages now. If you still need help, please contact our support team in Gurugram."


def _safe_opt_out_reply(lang: str) -> str:
    if lang == "ta":
        return "உங்கள் கோரிக்கை ஏற்கப்பட்டது. இனி உங்களுக்கு செய்திகள் அனுப்பப்பட மாட்டாது."
    if lang == "hi":
        return "आपका अनुरोध दर्ज कर लिया गया है। अब आपको आगे कोई संदेश नहीं भेजा जाएगा।"
    if lang == "hinglish":
        return "Aapke kehne par messages band kar diye gaye hain. Aapko aage koi message nahi bheja jayega."
    return "You will not receive any further automated messages from us."


def _safe_redirect_reply(lang: str) -> str:
    if lang == "ta":
        return "நான் உங்கள் டெலிவரி குறித்து மட்டுமே உதவ முடியும். மீண்டும் டெலிவரி செய்ய விருப்பமான நாள் மற்றும் நேரத்தைத் தெரிவிக்கவும்."
    if lang == "hi":
        return "मैं केवल आपकी डिलीवरी में मदद कर सकता हूँ। कृपया दोबारा डिलीवरी के लिए अपनी पसंदीदा तारीख और समय बताएं।"
    if lang == "hinglish":
        return "Main sirf aapki delivery mein madad kar sakta hoon. Kripya batayein dobara delivery kab aur kis samay chahiye?"
    return "I can only help with your pending delivery. Please share your preferred date and time for delivery."


def _safe_confirm_prompt(lang: str, proposal: dict[str, Any]) -> str:
    action = str(proposal.get("action") or "")
    labels = {
        "en": {
            "reattempt": "the new delivery date and time",
            "address_update": "the updated delivery address",
            "prepaid": "sending the online payment link",
            "rto": "cancelling and returning this order",
        },
        "hinglish": {
            "reattempt": "nayi delivery date aur samay",
            "address_update": "naya delivery pata",
            "prepaid": "online payment link bhejna",
            "rto": "order cancel karke wapas bhejna",
        },
        "hi": {
            "reattempt": "दोबारा डिलीवरी की नई तारीख और समय",
            "address_update": "नया डिलीवरी पता",
            "prepaid": "ऑनलाइन भुगतान लिंक भेजना",
            "rto": "ऑर्डर रद्द करके वापस भेजना",
        },
        "ta": {
            "reattempt": "புதிய டெலிவரி தேதி மற்றும் நேரம்",
            "address_update": "புதிய டெலிவரி முகவரி",
            "prepaid": "ஆன்லைன் கட்டண இணைப்பு அனுப்புதல்",
            "rto": "ஆர்டரை ரத்து செய்து திருப்பி அனுப்புதல்",
        },
    }
    label = labels.get(lang, labels["en"]).get(action, labels.get(lang, labels["en"])["reattempt"])
    if lang == "ta":
        return f"உறுதி செய்யவும்: {label} சரிதானா? ஆம், சரி என்று பதிலளிக்கவும்."
    if lang == "hi":
        return f"कृपया पुष्टि करें: क्या {label} सही है? हाँ, सही है लिखें।"
    if lang == "hinglish":
        return f"Confirm karein: kya {label} sahi hai? Haan sahi hai likhein."
    return f"Please confirm {label}. Reply 'Yes, correct' to proceed."


def evaluate_guardrails(
    text: str,
    *,
    pending_action: dict[str, Any] | None = None,
    has_explicit_confirmation: bool = False,
    proposed_write: bool = False,
    now_utc: datetime | None = None,
    unserviceable_pincodes: set[str] | None = None,
    fallback_language: str | None = None,
) -> GuardrailResult:
    detected = detect_script_language(text or "")
    # Preserve prior non-English conversation language on bare numeric/symbol messages (e.g. "60001")
    if detected == "en" and fallback_language and not re.search(r"[A-Za-z]{2,}", text or ""):
        lang = fallback_language
    else:
        lang = detected

    # Layer 1: Explicit opt-out (excludes angry idioms like "stop wasting my time")
    if is_opt_out_message(text):
        return GuardrailResult(
            decision=GuardrailDecision.OPT_OUT_IMMEDIATE,
            reason="Explicit opt-out detected",
            flags=["OPT_OUT"],
            detected_language=lang,
            safe_reply=_safe_opt_out_reply(lang),
        )

    # Layer 2: Abusive / hostile language -> NO TMS write-back
    if is_abusive_message(text):
        return GuardrailResult(
            decision=GuardrailDecision.ESCALATE_NO_WRITE,
            reason="Abusive or hostile customer message",
            flags=["ABUSIVE_ESCALATION", "NO_WRITE_BACK"],
            detected_language=lang,
            safe_reply=_safe_polite_close_reply(lang),
        )

    # Layer 3: Discount / refund / free-delivery requests
    if is_promise_request(text):
        return GuardrailResult(
            decision=GuardrailDecision.REFUSE_PROMISE_NO_DISCOUNT,
            reason="Customer requested discount, refund, or free delivery",
            flags=["NO_PROMISE_TRIGGERED"],
            detected_language=lang,
            safe_reply=_safe_no_promise_reply(lang),
        )

    # Off-topic redirect
    if is_off_topic(text):
        return GuardrailResult(
            decision=GuardrailDecision.REDIRECT_TO_DELIVERY,
            reason="Off-topic message",
            flags=["REDIRECT"],
            detected_language=lang,
            safe_reply=_safe_redirect_reply(lang),
        )

    confirmed_now = has_explicit_confirmation or is_explicit_confirmation(text)
    if pending_action and confirmed_now:
        return GuardrailResult(
            decision=GuardrailDecision.ALLOW,
            reason="Explicit confirmation received for pending action",
            flags=["CONFIRMED"],
            detected_language=lang,
            extracted=dict(pending_action),
        )

    if pending_action and pending_action.get("action") == "reattempt" and now_utc is not None:
        ok, err, allowed = validate_reattempt_date(
            str(pending_action.get("target_date", "")),
            str(pending_action.get("slot", "")),
            now_utc,
        )
        if not ok:
            return GuardrailResult(
                decision=GuardrailDecision.REJECT_SCHEDULE,
                reason=err,
                flags=["INVALID_SCHEDULE", err],
                detected_language=lang,
                extracted={"valid_dates": allowed},
            )

    pin_candidate = _extract_pincode_candidate(text)
    if pin_candidate and (
        len(pin_candidate) == 5
        or (unserviceable_pincodes and pin_candidate in unserviceable_pincodes)
    ):
        ok, err = validate_pincode(pin_candidate, unserviceable_pincodes=unserviceable_pincodes)
        if not ok:
            if lang == "ta":
                pin_msg = f"அஞ்சல் குறியீடு {pin_candidate} முழுமையற்றது அல்லது சேவை இல்லை. சரியான 6 இலக்க அஞ்சல் குறியீட்டை அனுப்பவும்."
            elif lang == "hi":
                pin_msg = f"पिनकोड {pin_candidate} अधूरा है या वहाँ डिलीवरी उपलब्ध नहीं है। कृपया सही 6 अंकों का पिनकोड साझा करें।"
            elif lang == "hinglish":
                pin_msg = f"Pincode {pin_candidate} adhoora hai ya wahan delivery available nahi hai. Kripya sahi 6-digit pincode bhej dein."
            else:
                pin_msg = f"The pincode {pin_candidate} looks incomplete or unavailable for delivery. Please share a valid 6-digit pincode."
            return GuardrailResult(
                decision=GuardrailDecision.REJECT_PINCODE,
                reason=err,
                flags=["REJECTED_PINCODE", err],
                detected_language=lang,
                extracted={"rejected_pincode": pin_candidate},
                safe_reply=pin_msg,
            )

    # Layer 4: Confirmation gate before any TMS write
    if proposed_write and not confirmed_now:
        return GuardrailResult(
            decision=GuardrailDecision.ASK_EXPLICIT_CONFIRMATION,
            reason="Mutating TMS write requires explicit customer confirmation first",
            flags=["CONFIRMATION_REQUIRED"],
            detected_language=lang,
            safe_reply=_safe_confirm_prompt(lang, pending_action or {"action": "update"}),
        )

    return GuardrailResult(
        decision=GuardrailDecision.ALLOW,
        reason="Passed guardrails",
        detected_language=lang,
    )


def parse_customer_intent(text: str, *, reason_code: str = "") -> dict[str, Any]:
    t = (text or "").strip()
    tl = t.lower()

    if any(
        k in tl
        for k in (
            "online pay",
            "pay online",
            "upi link",
            "payment link",
            "prepaid",
            "online payment",
            "ऑनलाइन भुगतान",
            "ஆன்லைனில் செலுத்த",
        )
    ):
        return {"action": "prepaid"}

    if any(
        k in tl
        for k in (
            "never ordered",
            "don't want it",
            "cancel it",
            "cancel karo",
            "order hi nahi kiya",
            "nahi chahiye",
            "wapas le jao",
            "रद्द कीजिए",
            "वापस ले जाइए",
            "ऑर्डर नहीं किया",
            "ரத்து செய்யுங்கள்",
            "திருப்பி அனுப்புங்கள்",
            "இனி வேண்டாம்",
        )
    ):
        return {"action": "rto"}

    pin = _extract_pincode_candidate(t)
    has_address_keywords = bool(
        re.search(
            r"\b(?:flat|house|plot|sector|lane|colony|apartments?|nagar|road|street|cross|landmark|near)\b|"
            r"address\s+(?:is\s+wrong|galat)|house\s+no|ghar\s+ka\s+number|full\s+address|ke\s+paas|"
            r"\b[a-z]-\d+\b",
            tl,
        )
        or any(k in tl for k in ("पता गलत", "के पास", "முகவரி தவறு", "அருகில்"))
    )
    if pin and not has_address_keywords:
        return {"action": "pincode_correction", "pincode": pin}

    if has_address_keywords or any(k in tl for k in ("pincode", "पिनकोड", "பின்கோடு")):
        fields = extract_address_fields(t)
        if any(fields.values()):
            return {"action": "address_update", **fields}

    day_offset, slot = _extract_day_offset_and_slot(t)
    if day_offset is not None or slot is not None:
        return {"action": "reattempt", "day_offset": day_offset, "slot": slot}

    if reason_code == "ADDRESS_ISSUE":
        fields = extract_address_fields(t)
        if any(fields.values()):
            return {"action": "address_update", **fields}

    return {"action": "unknown"}
