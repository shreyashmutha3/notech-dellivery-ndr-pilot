"""Per-reason_code resolution playbooks and 100% localized customer replies.

Every customer-facing message is written strictly in the customer's language and script
(English, Roman Hinglish, Devanagari Hindi, Tamil) with zero internal jargon such as
"reattempt", "rto", "address_update", "prepaid", or "opt-out".
"""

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


def slot_label(slot: str, lang: str) -> str:
    s = (slot or "").strip().lower()
    table = {
        "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
        "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
        "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
        "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
    }
    return table.get(lang, table["en"]).get(s, s)


def _format_full_address(details: dict[str, Any], city: str = "") -> str:
    parts = [
        str(details.get("line1") or "").strip(),
        str(details.get("landmark") or "").strip(),
        str(details.get("city") or city or "").strip(),
        str(details.get("pincode") or "").strip(),
    ]
    return ", ".join(p for p in parts if p)


def build_initial_outreach(event: NormalizedNDREvent, valid_dates_ist: list[str]) -> str:
    lang = event.effective_language
    brand = event.brand
    amt = int(event.cod_amount_inr)
    dates_str = ", ".join(valid_dates_ist[:3])

    if event.reason_code == "COD_NOT_READY":
        if lang == "ta":
            return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} (₹{amt}) ஆர்டருக்கு பணம் தயாராக இல்லை. ஆன்லைனில் செலுத்த இணைப்பு அனுப்பலாமா?"
        if lang == "hi":
            return f"नमस्ते {event.first_name_display}, आपके {brand} (₹{amt}) ऑर्डर के लिए नकद उपलब्ध नहीं था। क्या हम ऑनलाइन भुगतान का लिंक भेजें?"
        if lang == "hinglish":
            return f"Namaste {event.first_name_display}, aapke {brand} (₹{amt}) order ke liye cash ready nahi tha. Kya hum online payment link bhej dein?"
        return f"Hi {event.first_name_display}, cash wasn't ready for your {brand} (₹{amt}) order. Would you like an online payment link instead?"

    if event.reason_code == "ADDRESS_ISSUE":
        if lang == "ta":
            return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} ஆர்டரைச் சேர்க்க வீட்டு எண், அருகிலுள்ள அடையாளம் மற்றும் 6 இலக்க அஞ்சல் குறியீட்டை அனுப்பவும்."
        if lang == "hi":
            return f"नमस्ते {event.first_name_display}, आपके {brand} ऑर्डर की डिलीवरी के लिए कृपया मकान नंबर, नजदीकी जगह (लैंडमार्क) और 6 अंकों का पिनकोड साझा करें।"
        if lang == "hinglish":
            return f"Namaste {event.first_name_display}, aapke {brand} order ke liye ghar ka number, aas-paas ki jagah aur 6-digit pincode bhej dein."
        return f"Hi {event.first_name_display}, to deliver your {brand} order, please share your house or flat number, nearby landmark, and 6-digit pincode."

    if event.reason_code == "CUSTOMER_REFUSED":
        if lang == "ta":
            return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} (₹{amt}) ஆர்டர் ஏற்கப்படவில்லை. மீண்டும் அனுப்பலாமா அல்லது ரத்து செய்து திருப்பி அனுப்பலாமா?"
        if lang == "hi":
            return f"नमस्ते {event.first_name_display}, आपका {brand} (₹{amt}) ऑर्डर स्वीकार नहीं किया गया था। क्या हम इसे दोबारा भेजें या वापस लौटा दें?"
        if lang == "hinglish":
            return f"Namaste {event.first_name_display}, aapka {brand} (₹{amt}) order receive nahi hua tha. Kya dobara bhejein ya wapas bhej dein?"
        return f"Hi {event.first_name_display}, your {brand} (₹{amt}) order was not accepted. Would you like us to try delivering again or return it?"

    # CUSTOMER_NOT_REACHABLE / FUTURE_DELIVERY_REQUESTED
    if lang == "ta":
        return f"வணக்கம் {event.first_name_display}, உங்கள் {brand} (₹{amt}) ஆர்டரைச் சேர்க்க முடியவில்லை. {dates_str} தேதிகளில் காலை, மதியம் அல்லது மாலை எப்போது அனுப்பலாம்?"
    if lang == "hi":
        return f"नमस्ते {event.first_name_display}, आपके {brand} (₹{amt}) ऑर्डर की डिलीवरी नहीं हो सकी। {dates_str} में सुबह, दोपहर या शाम कब भेजें?"
    if lang == "hinglish":
        return f"Namaste {event.first_name_display}, aapke {brand} (₹{amt}) order ki delivery nahi ho saki. {dates_str} mein subah, dopahar ya shaam kab bhejein?"
    return f"Hi {event.first_name_display}, we couldn't deliver your {brand} (₹{amt}) order. Which time works on {dates_str} (morning, afternoon, or evening)?"


def format_action_confirmation(
    action_payload: dict[str, Any],
    *,
    lang: str,
    cod_amount_inr: float,
    city: str = "",
) -> str:
    action = action_payload.get("action")
    amt = int(cod_amount_inr)

    if action == "reattempt":
        d = str(action_payload.get("target_date") or "")
        sl = slot_label(str(action_payload.get("slot") or ""), lang)
        if lang == "ta":
            return f"உறுதி செய்யவும்: {d} அன்று {sl} நேரத்தில் மீண்டும் டெலிவரி செய்யலாமா? ஆம், சரி என்று பதிலளிக்கவும்."
        if lang == "hi":
            return f"कृपया पुष्टि करें: क्या हम {d} को {sl} में दोबारा डिलीवरी करें? हाँ, सही है लिखें।"
        if lang == "hinglish":
            return f"Confirm karein: kya hum {d} ko {sl} mein dobara delivery bhejein? Haan sahi hai likhein."
        return f"Please confirm: should we deliver your order again on {d} in the {sl}? Reply 'Yes, correct' to proceed."

    if action == "address_update":
        full_addr = _format_full_address(action_payload, city=city)
        if lang == "ta":
            return f"உறுதி செய்யவும்: புதிய முகவரி {full_addr} சரிதானா? ஆம், சரி என்று பதிலளிக்கவும்."
        if lang == "hi":
            return f"कृपया पुष्टि करें: नया पता {full_addr} — क्या यह सही है? हाँ, सही है लिखें।"
        if lang == "hinglish":
            return f"Confirm karein: naya pata {full_addr} — kya yeh sahi hai? Haan sahi hai likhein."
        return f"Please confirm this full delivery address: {full_addr}. Reply 'Yes, correct' to update it."

    if action == "prepaid":
        if lang == "ta":
            return f"உறுதி செய்யவும்: ₹{amt} தொகைக்கு ஆன்லைன் கட்டண இணைப்பு அனுப்பலாமா? ஆம், சரி என்று பதிலளிக்கவும்."
        if lang == "hi":
            return f"कृपया पुष्टि करें: क्या हम ₹{amt} के लिए ऑनलाइन भुगतान का लिंक भेजें? हाँ, सही है लिखें।"
        if lang == "hinglish":
            return f"Confirm karein: kya hum ₹{amt} ka online payment link bhej dein? Haan sahi hai likhein."
        return f"Please confirm: should we send an online payment link for ₹{amt}? Reply 'Yes, correct' to proceed."

    if action == "rto":
        if lang == "ta":
            return "உறுதி செய்யவும்: இந்த ஆர்டரை ரத்து செய்து திருப்பி அனுப்பலாமா? ஆம், சரி என்று பதிலளிக்கவும்."
        if lang == "hi":
            return "कृपया पुष्टि करें: क्या हम यह ऑर्डर रद्द करके वापस भेज दें? हाँ, सही है लिखें।"
        if lang == "hinglish":
            return "Confirm karein: kya hum yeh order cancel karke wapas bhej dein? Haan sahi hai likhein."
        return "Please confirm: should we cancel this order and return it to the sender? Reply 'Yes, correct' to proceed."

    return format_clarify(lang)


def format_action_completed(
    action: str,
    *,
    lang: str,
    cod_amount_inr: float,
    details: dict[str, Any],
    city: str = "",
    payment_link: str | None = None,
    valid_dates: list[str] | None = None,
) -> str:
    amt = int(cod_amount_inr)
    dates_str = ", ".join((valid_dates or [])[:3])

    if action == "reattempt":
        d = str(details.get("date") or details.get("target_date") or "")
        sl = slot_label(str(details.get("slot") or ""), lang)
        if lang == "ta":
            return f"உறுதியானது! உங்கள் ஆர்டர் {d} அன்று {sl} நேரத்தில் மீண்டும் டெலிவரி செய்யப்படும்."
        if lang == "hi":
            return f"पक्का हो गया! आपका ऑर्डर {d} को {sl} में दोबारा डिलीवरी के लिए तय कर दिया गया है।"
        if lang == "hinglish":
            return f"Confirm ho gaya! Aapka order {d} ko {sl} mein dobara delivery ke liye set ho gaya hai."
        return f"All set! Your next delivery is scheduled for {d} in the {sl}."

    if action == "address_update":
        full_addr = _format_full_address(details, city=city)
        if lang == "ta":
            base = f"உறுதியானது! உங்கள் டெலிவரி முகவரி {full_addr} என மாற்றப்பட்டுள்ளது."
            if dates_str:
                return f"{base} {dates_str} தேதிகளில் காலை, மதியம் அல்லது மாலை எப்போது அனுப்பலாம்?"
            return base
        if lang == "hi":
            base = f"पक्का हो गया! आपका डिलीवरी पता अब {full_addr} कर दिया गया है।"
            if dates_str:
                return f"{base} अब {dates_str} में सुबह, दोपहर या शाम कब डिलीवरी करें?"
            return base
        if lang == "hinglish":
            base = f"Confirm ho gaya! Aapka delivery address ab {full_addr} update ho gaya hai."
            if dates_str:
                return f"{base} Ab {dates_str} mein subah, dopahar ya shaam kab delivery bhejein?"
            return base
        base = f"All set! Your delivery address has been updated to: {full_addr}."
        if dates_str:
            return f"{base} Which date and time works for delivery on {dates_str} (morning, afternoon, or evening)?"
        return base

    if action == "prepaid":
        if lang == "ta":
            base = (
                f"நன்றி! ₹{amt} தொகைக்கான ஆன்லைன் கட்டண இணைப்பு: {payment_link} — கட்டணம் இன்னும் நிலுவையில் உள்ளது."
                if payment_link
                else f"நன்றி! ₹{amt} தொகைக்கான ஆன்லைன் கட்டண இணைப்பு உருவாக்கப்பட்டுள்ளது — கட்டணம் இன்னும் நிலுவையில் உள்ளது."
            )
            if dates_str:
                return f"{base} விருப்பமான டெலிவரி தேதி மற்றும் நேரத்தையும் ({dates_str}: காலை, மதியம், மாலை) தெரிவிக்கவும்."
            return base
        if lang == "hi":
            base = (
                f"धन्यवाद! ₹{amt} का ऑनलाइन भुगतान लिंक तैयार है: {payment_link} — भुगतान अभी लंबित है।"
                if payment_link
                else f"धन्यवाद! ₹{amt} का ऑनलाइन भुगतान लिंक तैयार है — भुगतान अभी लंबित है।"
            )
            if dates_str:
                return f"{base} कृपया अपनी पसंदीदा डिलीवरी तारीख और समय ({dates_str}: सुबह, दोपहर या शाम) भी बताएं।"
            return base
        if lang == "hinglish":
            base = (
                f"Shukriya! ₹{amt} ka online payment link ready hai: {payment_link} — payment abhi pending hai."
                if payment_link
                else f"Shukriya! ₹{amt} ka online payment link ready hai — payment abhi pending hai."
            )
            if dates_str:
                return f"{base} Kripya pasandeeda delivery date aur samay ({dates_str}: subah, dopahar ya shaam) bhi batayein."
            return base
        base = (
            f"Done! Here is your online payment link for ₹{amt}: {payment_link}. Payment is currently pending."
            if payment_link
            else f"Done! Your online payment link for ₹{amt} has been created. Payment is currently pending."
        )
        if dates_str:
            return f"{base} Which date and time works for delivery on {dates_str} (morning, afternoon, or evening)?"
        return base

    if action == "rto":
        if lang == "ta":
            return "உறுதியானது! உங்கள் ஆர்டர் ரத்து செய்யப்பட்டு அனுப்பியவருக்குத் திருப்பி அனுப்ப குறிக்கப்பட்டுள்ளது."
        if lang == "hi":
            return "पक्का हो गया! आपका ऑर्डर रद्द कर दिया गया है और भेजने वाले को वापस लौटाया जाएगा।"
        if lang == "hinglish":
            return "Confirm ho gaya! Aapka order cancel kar diya gaya hai aur bhejne wale ko wapas bhej diya jayega."
        return "Done! Your order has been cancelled and marked to be returned to the sender."

    return format_clarify(lang)


def format_pincode_rejected(pin: str, lang: str) -> str:
    shown = pin or "—"
    if lang == "ta":
        return f"அஞ்சல் குறியீடு {shown} முழுமையற்றது அல்லது சேவை இல்லை. தயவுசெய்து சரியான 6 இலக்க அஞ்சல் குறியீட்டை அனுப்பவும்."
    if lang == "hi":
        return f"पिनकोड {shown} अधूरा है या वहाँ डिलीवरी उपलब्ध नहीं है। कृपया सही 6 अंकों का पिनकोड साझा करें।"
    if lang == "hinglish":
        return f"Pincode {shown} adhoora hai ya wahan delivery available nahi hai. Kripya sahi 6-digit pincode bhej dein."
    return f"The pincode {shown} looks incomplete or unavailable for delivery. Please share a valid 6-digit pincode."


def format_schedule_rejected(target_date: str, valid_dates: list[str], lang: str) -> str:
    dates_str = ", ".join(valid_dates)
    if lang == "ta":
        return f"மன்னிக்கவும், {target_date} தேதிக்கு டெலிவரி இல்லை. தயவுசெய்து {dates_str} தேதிகளில் ஒன்றைத் தேர்ந்தெடுக்கவும்."
    if lang == "hi":
        return f"माफ़ कीजिए, {target_date} को डिलीवरी उपलब्ध नहीं है। कृपया {dates_str} में से कोई तारीख चुनें।"
    if lang == "hinglish":
        return f"Maaf kijiye, {target_date} ko delivery available nahi hai. Kripya {dates_str} mein se koi date chunein."
    return f"Sorry, delivery is not available on {target_date}. Please pick one of these dates: {dates_str}."


def format_human_handoff(lang: str) -> str:
    if lang == "ta":
        return "உங்கள் கோரிக்கையை குருகிராமில் உள்ள எங்கள் உதவி குழுவிடம் ஒப்படைத்துள்ளேன். அவர்கள் விரைவில் உங்களுக்கு உதவுவார்கள்."
    if lang == "hi":
        return "मैंने आपका अनुरोध हमारी गुरुग्राम सहायता टीम को भेज दिया है। वे शीघ्र ही आपकी सहायता करेंगे।"
    if lang == "hinglish":
        return "Maine aapka message hamari Gurugram support team ko de diya hai. Ve jald hi aapki madad karenge."
    return "I've passed your message to our support team in Gurugram, and they will help you shortly."


def format_clarify(lang: str) -> str:
    if lang == "ta":
        return "உங்கள் ஆர்டருக்கு மீண்டும் நேரம் குறிக்க, முகவரி மாற்ற, ஆன்லைனில் செலுத்த அல்லது ரத்து செய்ய வேண்டுமா என்று தெரிவிக்கவும்."
    if lang == "hi":
        return "कृपया बताएं कि आप दोबारा डिलीवरी का समय बदलना, पता सुधारना, ऑनलाइन भुगतान करना या ऑर्डर रद्द करना चाहते हैं।"
    if lang == "hinglish":
        return "Kripya batayein: kya aap delivery time badalna, pata theek karna, online payment karna, ya order cancel karna chahte hain?"
    return "Could you let us know if you'd like to reschedule, update your address, pay online, or cancel the order?"
