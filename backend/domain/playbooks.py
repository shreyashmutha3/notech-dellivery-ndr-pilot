"""Per-reason_code resolution playbooks for the Dellivery NDR Rescue Pilot."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from backend.domain.models import NormalizedNDREvent


@dataclass(frozen=True)
class PlaybookSpec:
    reason_code: str
    default_action: str
    requires_confirmation: bool
    requires_pincode_verification: bool
    description: str


PLAYBOOKS: dict[str, PlaybookSpec] = {
    "CUSTOMER_NOT_REACHABLE": PlaybookSpec(
        reason_code="CUSTOMER_NOT_REACHABLE",
        default_action="reattempt",
        requires_confirmation=True,
        requires_pincode_verification=False,
        description="Offer valid date (today..+3d IST, no Sundays) & slot (morning/afternoon/evening), confirm, then reschedule.",
    ),
    "FUTURE_DELIVERY_REQUESTED": PlaybookSpec(
        reason_code="FUTURE_DELIVERY_REQUESTED",
        default_action="reattempt",
        requires_confirmation=True,
        requires_pincode_verification=False,
        description="Confirm requested date & slot inside window (no Sundays), or escalate to desk if > +3 days.",
    ),
    "COD_NOT_READY": PlaybookSpec(
        reason_code="COD_NOT_READY",
        default_action="prepaid",
        requires_confirmation=True,
        requires_pincode_verification=False,
        description="Offer official prepaid payment link for full COD amount (NO discounts) or COD re-attempt.",
    ),
    "CUSTOMER_REFUSED": PlaybookSpec(
        reason_code="CUSTOMER_REFUSED",
        default_action="rto",
        requires_confirmation=True,
        requires_pincode_verification=False,
        description="Do NOT argue. Confirm cancellation/return non-argumentatively and mark RTO if insisted.",
    ),
    "ADDRESS_ISSUE": PlaybookSpec(
        reason_code="ADDRESS_ISSUE",
        default_action="address_update",
        requires_confirmation=True,
        requires_pincode_verification=True,
        description="Collect house/flat street line1, landmark, and verified 6-digit pincode before confirming update.",
    ),
}


def get_playbook(reason_code: str) -> PlaybookSpec:
    return PLAYBOOKS.get(
        reason_code,
        PlaybookSpec(
            reason_code=reason_code,
            default_action="reattempt",
            requires_confirmation=True,
            requires_pincode_verification=False,
            description="Fallback playbook: clarify customer preference and confirm before any TMS write.",
        ),
    )


def build_initial_outreach(event: NormalizedNDREvent, valid_dates_ist: list[str]) -> str:
    """Build a zero-PII first outbound greeting aligned with reason_code and fallback language."""
    lang = event.effective_language
    brand = event.brand
    amt = int(event.cod_amount_inr)
    dates_str = ", ".join(valid_dates_ist[:3])

    if event.reason_code == "COD_NOT_READY":
        if lang == "ta":
            return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} (₹{amt}) டெலிவரிக்கு பணம் தயாராக இல்லை. ஆன்லைனில் செலுத்த இணைப்பு அனுப்பலாமா?"
        if lang == "hi":
            return f"नमस्ते {event.first_name_display}, आपके {brand} (₹{amt}) ऑर्डर के लिए नकद उपलब्ध नहीं था। क्या हम ऑनलाइन भुगतान लिंक भेजें?"
        if lang == "hinglish":
            return f"Hi {event.first_name_display}, aapke {brand} (₹{amt}) order ke liye cash ready nahi tha. Kya hum online payment link bhej dein?"
        return f"Hi {event.first_name_display}, cash wasn't ready for your {brand} (₹{amt}) order. Would you like an online prepaid payment link?"

    if event.reason_code == "ADDRESS_ISSUE":
        if lang == "ta":
            return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} டெலிவரி முகவரியை உறுதிப்படுத்த வீட்டு எண், அடையாளம் (landmark) மற்றும் 6 இலக்க பின்கோடை அனுப்பவும்."
        if lang == "hi":
            return f"नमस्ते {event.first_name_display}, आपके {brand} ऑर्डर के लिए कृपया मकान नंबर, लैंडमार्क और 6 अंकों का पिनकोड साझा करें।"
        if lang == "hinglish":
            return f"Hi {event.first_name_display}, aapke {brand} order ke liye ghar ka number, landmark aur 6-digit pincode bhej dein."
        return f"Hi {event.first_name_display}, to deliver your {brand} order, please share your house/flat number, landmark, and 6-digit pincode."

    if event.reason_code == "CUSTOMER_REFUSED":
        if lang == "ta":
            return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} (₹{amt}) ஆர்டர் நிராகரிக்கப்பட்டது. மீண்டும் டெலிவரி செய்யலாமா அல்லது திருப்பி அனுப்பலாமா?"
        if lang == "hi":
            return f"नमस्ते {event.first_name_display}, आपका {brand} (₹{amt}) ऑर्डर अस्वीकार किया गया। क्या आप दोबारा डिलीवरी चाहते हैं या इसे वापस भेज दें?"
        if lang == "hinglish":
            return f"Hi {event.first_name_display}, aapka {brand} (₹{amt}) order refuse hua tha. Kya re-delivery schedule karein ya return?"
        return f"Hi {event.first_name_display}, your {brand} (₹{amt}) order was refused. Would you like a re-attempt or to confirm a return?"

    # CUSTOMER_NOT_REACHABLE / FUTURE_DELIVERY_REQUESTED
    if lang == "ta":
        return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} (₹{amt}) டெலிவரி நடைபெறவில்லை. {dates_str} தேதிகளில் காலை/மதியம்/மாலை எப்போது வரலாம்?"
    if lang == "hi":
        return f"नमस्ते {event.first_name_display}, आपके {brand} (₹{amt}) ऑर्डर की डिलीवरी नहीं हो सकी। {dates_str} में सुबह/दोपहर/शाम कब भेजें?"
    if lang == "hinglish":
        return f"Hi {event.first_name_display}, aapka {brand} (₹{amt}) delivery miss ho gaya. {dates_str} mein morning/afternoon/evening kab bhejein?"
    return f"Hi {event.first_name_display}, we missed delivering your {brand} (₹{amt}) order. Which slot works on {dates_str} (morning/afternoon/evening)?"


def format_action_confirmation(action_payload: dict[str, Any], *, lang: str, cod_amount_inr: float) -> str:
    action = action_payload.get("action")
    amt = int(cod_amount_inr)
    if action == "reattempt":
        detail = f"{action_payload.get('target_date')} ({action_payload.get('slot')})"
    elif action == "address_update":
        detail = f"updated address (pincode {action_payload.get('pincode')})"
    elif action == "prepaid":
        detail = f"online prepaid payment link for ₹{amt}"
    elif action == "rto":
        detail = "cancelling and returning this order (RTO)"
    else:
        detail = str(action)

    if lang == "ta":
        return f"உறுதி செய்யவும்: {detail}. ஆம், சரி என்று பதிலளிக்கவும்."
    if lang == "hi":
        return f"कृपया पुष्टि करें: {detail}। हाँ, सही है लिखें।"
    if lang == "hinglish":
        return f"Confirm karein: {detail}. Haan sahi hai likhein."
    return f"Please confirm: {detail}. Reply 'Yes, correct' to proceed."
