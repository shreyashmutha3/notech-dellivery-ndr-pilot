import React, { useMemo, useState } from "react";

// ---------------------------------------------------------------------------
// Grounded Pilot Data (aligned with ndr_events.jsonl & eval_harness.py)
// ---------------------------------------------------------------------------

const DATASET_REASONS = [
  {
    key: "CUSTOMER_NOT_REACHABLE",
    label: "Customer Not Reachable",
    count: 757,
    pct: 37.9,
    barColor: "bg-sky-500",
    flow: "Slot Reschedule",
  },
  {
    key: "ADDRESS_ISSUE",
    label: "Address Issue",
    count: 462,
    pct: 23.1,
    barColor: "bg-amber-500",
    flow: "Address Fix + Pincode Check",
  },
  {
    key: "FUTURE_DELIVERY_REQUESTED",
    label: "Future Delivery Requested",
    count: 270,
    pct: 13.5,
    barColor: "bg-indigo-500",
    flow: "Slot Reschedule",
  },
  {
    key: "CUSTOMER_REFUSED",
    label: "Customer Refused",
    count: 266,
    pct: 13.3,
    barColor: "bg-rose-500",
    flow: "Polite Return (RTO)",
  },
  {
    key: "COD_NOT_READY",
    label: "Cash Not Ready",
    count: 245,
    pct: 12.3,
    barColor: "bg-emerald-500",
    flow: "COD-to-Prepaid Link",
  },
];

const LANGUAGE_MIX = [
  { label: "Hindi / Hinglish", count: 675, pct: 33.8, color: "bg-indigo-500" },
  { label: "Not Set (Auto-Routed by City)", count: 613, pct: 30.7, color: "bg-sky-500" },
  { label: "English", count: 452, pct: 22.6, color: "bg-emerald-500" },
  { label: "Tamil", count: 260, pct: 13.0, color: "bg-amber-500" },
];

const RESCUE_FLOWS = [
  {
    title: "Slot Reschedule",
    badge: "51% of failed attempts",
    desc: "Reaches customers within 30 minutes to pick a valid re-delivery window (today through +3 days, excluding Sundays) in Morning, Afternoon, or Evening.",
    guardrail: "Confirms date & slot before booking; never double-books a courier.",
    color: "text-sky-600 bg-sky-50 border-sky-200",
    darkColor: "text-sky-300 bg-sky-950/60 border-sky-800/70",
  },
  {
    title: "Address Fix + Pincode Check",
    badge: "23% of failed attempts",
    desc: "Collects house/flat number, nearby landmark, and full 6-digit pincode. Verifies serviceability before saving the corrected address.",
    guardrail: "Blocks incomplete 5-digit pincodes and scrubs alternate phones.",
    color: "text-amber-700 bg-amber-50 border-amber-200",
    darkColor: "text-amber-300 bg-amber-950/60 border-amber-800/70",
  },
  {
    title: "COD-to-Prepaid Payment Link",
    badge: "12% of failed attempts",
    desc: "When customers lack cash at the doorstep, offers an official online payment link for the exact order total so the next attempt completes smoothly.",
    guardrail: "Never offers unauthorized discounts, coupons, or free delivery.",
    color: "text-emerald-700 bg-emerald-50 border-emerald-200",
    darkColor: "text-emerald-300 bg-emerald-950/60 border-emerald-800/70",
  },
];

const INITIAL_QUEUE = [
  {
    ndr_id: "NDRSAMPLE00547",
    awb: "DLVSAMPLE100546",
    brand: "The Souled Store",
    customerName: "Imran N.",
    city: "Patna",
    pincode: "800045",
    phoneRaw: "+91 94630 27687",
    addressRaw: "400, Sector 12, Patna 800045",
    codAmount: 1049,
    attemptNo: 2,
    reason: "Cash Not Ready",
    language: "Hindi",
    status: "Rescued",
    slaMinutes: 11,
    remindersUsed: 0,
    optedOut: false,
    humanTakeover: false,
    needsHygiene: false,
    lockVersion: 2,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "10:16 AM",
        text: "नमस्ते Imran, आपके The Souled Store (₹1,049) ऑर्डर के लिए नकद उपलब्ध नहीं था। क्या आप ऑनलाइन भुगतान करना चाहेंगे?",
      },
      {
        id: "m2",
        sender: "customer",
        time: "10:19 AM",
        text: "नकद नहीं था। क्या मैं ऑनलाइन भुगतान कर सकता हूँ?",
      },
      {
        id: "m3",
        sender: "bot",
        time: "10:19 AM",
        text: "कृपया पुष्टि करें: ₹1,049 का आधिकारिक ऑनलाइन भुगतान लिंक भेजें? (कोई अतिरिक्त छूट लागू नहीं है।) हाँ, सही है लिखें।",
      },
      {
        id: "m4",
        sender: "customer",
        time: "10:21 AM",
        text: "हाँ, सही है",
      },
      {
        id: "m5",
        sender: "system",
        time: "10:21 AM",
        text: "Official prepaid payment link triggered safely (duplicate-protected).",
      },
    ],
    auditTrail: [
      { time: "10:05 AM", event: "Failed delivery received from delivery feed (Attempt #2)" },
      { time: "10:16 AM", event: "First outreach sent in Hindi within 11 min (30-min target met)" },
      { time: "10:19 AM", event: "Safety check passed: no discount promised; confirmation requested" },
      { time: "10:21 AM", event: "Confirmed payment link sent · record locked at version 2" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00014",
    awb: "DLVSAMPLE100013",
    brand: "Sugar Cosmetics",
    customerName: "Ganesh R.",
    city: "Hyderabad",
    pincode: "500090",
    phoneRaw: "+91 99346 88443",
    addressRaw: "200, Gandhi Nagar, Hyderabad 500090",
    codAmount: 349,
    attemptNo: 1,
    reason: "Address Issue",
    language: "English",
    status: "Needs Attention",
    slaMinutes: 9,
    remindersUsed: 0,
    optedOut: false,
    humanTakeover: false,
    needsHygiene: true,
    lockVersion: 1,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "11:34 AM",
        text: "Hi Ganesh, our courier needed your house/flat number to deliver your Sugar Cosmetics (₹349) order. Please share house/flat no., landmark, and 6-digit pincode.",
      },
      {
        id: "m2",
        sender: "customer",
        time: "11:38 AM",
        text: "Address is wrong. Flat 302, Shanti Apartments, near SBI ATM, pincode 50009, call me at 9934688443",
      },
      {
        id: "m3",
        sender: "system",
        time: "11:38 AM",
        text: "Safety check blocked incomplete 5-digit pincode (50009). Alternate phone hidden before AI review.",
      },
      {
        id: "m4",
        sender: "bot",
        time: "11:38 AM",
        text: "Thanks! The pincode 50009 looks incomplete (needs 6 digits). Could you please reply with the full 6-digit pincode?",
      },
    ],
    auditTrail: [
      { time: "11:25 AM", event: "Address hygiene flagged: missing house number & landmark" },
      { time: "11:34 AM", event: "First outreach sent in English (9 min elapsed)" },
      { time: "11:38 AM", event: "Privacy filter scrubbed phone number from chat before AI analysis" },
      { time: "11:38 AM", event: "Incomplete pincode 50009 rejected before updating delivery record" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00025",
    awb: "DLVSAMPLE100024",
    brand: "boAt",
    customerName: "Karthik S.",
    city: "Mumbai",
    pincode: "400044",
    phoneRaw: "+91 92150 61895",
    addressRaw: "122, Sector 12, Mumbai 400044",
    codAmount: 799,
    attemptNo: 1,
    reason: "Future Delivery Requested",
    language: "Hinglish",
    status: "Rescued",
    slaMinutes: 13,
    remindersUsed: 0,
    optedOut: false,
    humanTakeover: false,
    needsHygiene: false,
    lockVersion: 2,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "12:05 PM",
        text: "Hi Karthik, aapka boAt (₹799) delivery miss ho gaya. Kal ya parso morning/afternoon/evening mein kab bhejein?",
      },
      {
        id: "m2",
        sender: "customer",
        time: "12:12 PM",
        text: "Main ghar pe nahi tha, parso subah theek hai",
      },
      {
        id: "m3",
        sender: "bot",
        time: "12:12 PM",
        text: "Confirm karein: Day after tomorrow (Morning slot, 9 AM–12 PM) ko re-delivery schedule karein? Haan sahi hai likhein.",
      },
      {
        id: "m4",
        sender: "customer",
        time: "12:15 PM",
        text: "Haan sahi hai",
      },
    ],
    auditTrail: [
      { time: "11:52 AM", event: "Failed delivery logged (language switched to Hinglish on reply)" },
      { time: "12:05 PM", event: "First outreach sent within 13 min" },
      { time: "12:15 PM", event: "Date checked (weekday, within +3 days) · re-attempt booked" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00016",
    awb: "DLVSAMPLE100015",
    brand: "Bombay Shaving Co",
    customerName: "Pooja S.",
    city: "Chennai",
    pincode: "600096",
    phoneRaw: "+91 96765 79125",
    addressRaw: "310, Sector 12, Chennai 600096",
    codAmount: 949,
    attemptNo: 2,
    reason: "Customer Not Reachable",
    language: "Tamil",
    status: "Rescued",
    slaMinutes: 8,
    remindersUsed: 1,
    optedOut: false,
    humanTakeover: false,
    needsHygiene: false,
    lockVersion: 2,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "09:02 AM",
        text: "வணக்கம் Pooja, உங்கள் Bombay Shaving Co (₹949) டெலிவரி நடைபெறவில்லை. எப்போது மீண்டும் அனுப்பலாம்?",
      },
      {
        id: "m2",
        sender: "system",
        time: "09:47 AM",
        text: "1 polite reminder sent (maximum reminder limit reached: 1 of 1).",
      },
      {
        id: "m3",
        sender: "customer",
        time: "10:03 AM",
        text: "மன்னிக்கவும், போன் எடுக்கவில்லை. நாளை மாலை அனுப்புங்கள்.",
      },
      {
        id: "m4",
        sender: "customer",
        time: "10:05 AM",
        text: "ஆம், சரி",
      },
    ],
    auditTrail: [
      { time: "08:54 AM", event: "Priority Attempt #2 queued ahead of Attempt #1" },
      { time: "09:47 AM", event: "Single allowed reminder sent (1/1 cap enforced)" },
      { time: "10:05 AM", event: "Re-attempt confirmed in Tamil for tomorrow evening" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00009",
    awb: "DLVSAMPLE100008",
    brand: "Bewakoof",
    customerName: "Rohan K.",
    city: "Delhi",
    pincode: "110014",
    phoneRaw: "+91 96041 41179",
    addressRaw: "65, Sector 12, Delhi 110014",
    codAmount: 1149,
    attemptNo: 2,
    reason: "Customer Not Reachable",
    language: "Hinglish",
    status: "Escalated",
    slaMinutes: 16,
    remindersUsed: 1,
    optedOut: false,
    humanTakeover: true,
    needsHygiene: false,
    lockVersion: 3,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "02:10 PM",
        text: "Hi Rohan, aapka Bewakoof (₹1,149) order delivery miss ho gaya. Re-delivery ke liye kab available hain?",
      },
      {
        id: "m2",
        sender: "customer",
        time: "02:18 PM",
        text: "Pagal ho kya, baar baar message kyun kar rahe ho. Discount do warna cancel.",
      },
      {
        id: "m3",
        sender: "bot",
        time: "02:18 PM",
        text: "Pareshani ke liye maaf kijiye. Main automated messages rok raha hoon. Hum discount offer nahi kar sakte — madad ke liye hamara Gurugram desk connect ho raha hai.",
      },
      {
        id: "m4",
        sender: "system",
        time: "02:19 PM",
        text: "Escalated to Gurugram NDR Desk with no automated delivery change.",
      },
    ],
    auditTrail: [
      { time: "01:54 PM", event: "Failed delivery ingested (language fallback: Hinglish for Delhi)" },
      { time: "02:18 PM", event: "De-escalation triggered + unauthorized discount blocked" },
      { time: "02:19 PM", event: "Agent Priya took over thread (bot paused · version 3)" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00010",
    awb: "DLVSAMPLE100009",
    brand: "Mamaearth",
    customerName: "Priya P.",
    city: "Lucknow",
    pincode: "226087",
    phoneRaw: "+91 93078 19881",
    addressRaw: "316, Station Road, Lucknow 226087",
    codAmount: 349,
    attemptNo: 1,
    reason: "Customer Refused",
    language: "Hindi",
    status: "Needs Attention",
    slaMinutes: 21,
    remindersUsed: 0,
    optedOut: false,
    humanTakeover: false,
    needsHygiene: false,
    lockVersion: 1,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "03:02 PM",
        text: "नमस्ते Priya, आपका Mamaearth (₹349) ऑर्डर अस्वीकार किया गया था। क्या आप दोबारा डिलीवरी चाहते हैं या इसे वापस भेज दें?",
      },
      {
        id: "m2",
        sender: "customer",
        time: "03:07 PM",
        text: "मैंने यह ऑर्डर नहीं किया। रद्द कीजिए।",
      },
      {
        id: "m3",
        sender: "bot",
        time: "03:07 PM",
        text: "कोई बात नहीं। कभी-कभी परिवार के किसी सदस्य ने ऑर्डर किया हो सकता है। क्या आप पुष्टि करते हैं कि हम इसे रद्द करके वापस (RTO) भेज दें?",
      },
    ],
    auditTrail: [
      { time: "02:41 PM", event: "Customer refusal ('never ordered') ingested" },
      { time: "03:07 PM", event: "Polite zero-argument response sent; awaiting final return confirmation" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00005",
    awb: "DLVSAMPLE100004",
    brand: "Plum",
    customerName: "Kavya K.",
    city: "Bengaluru",
    pincode: "560076",
    phoneRaw: "+91 94129 83058",
    addressRaw: "218, Gandhi Nagar, Bengaluru 560076",
    codAmount: 999,
    attemptNo: 2,
    reason: "Customer Not Reachable",
    language: "English",
    status: "Opted Out",
    slaMinutes: 12,
    remindersUsed: 0,
    optedOut: true,
    humanTakeover: false,
    needsHygiene: false,
    lockVersion: 2,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "04:10 PM",
        text: "Hi Kavya, we missed delivering your Plum (₹999) order. Would you like to schedule a re-attempt?",
      },
      {
        id: "m2",
        sender: "customer",
        time: "04:13 PM",
        text: "STOP",
      },
      {
        id: "m3",
        sender: "bot",
        time: "04:13 PM",
        text: "You have been opted out immediately and will not receive any further automated messages.",
      },
      {
        id: "m4",
        sender: "system",
        time: "04:13 PM",
        text: "Customer permanently suppressed across all channels. Automated & queued messages blocked.",
      },
    ],
    auditTrail: [
      { time: "03:58 PM", event: "Language not set in feed → auto-routed to English for Bengaluru" },
      { time: "04:13 PM", event: "STOP opt-out received · immediate suppression confirmed once" },
      { time: "04:13 PM", event: "Thread locked permanently to prevent any future outreach" },
    ],
  },
  {
    ndr_id: "NDRSAMPLE00021",
    awb: "DLVSAMPLE100020",
    brand: "Wakefit",
    customerName: "Divya G.",
    city: "Pune",
    pincode: "411016",
    phoneRaw: "+91 91936 33031",
    addressRaw: "70, MG Road, Pune 411016",
    codAmount: 1649,
    attemptNo: 2,
    reason: "Customer Not Reachable",
    language: "English",
    status: "Needs Attention",
    slaMinutes: 27,
    remindersUsed: 1,
    optedOut: false,
    humanTakeover: false,
    needsHygiene: false,
    lockVersion: 1,
    messages: [
      {
        id: "m1",
        sender: "bot",
        time: "11:02 AM",
        text: "Hi Divya, we missed delivering your Wakefit (₹1,649) order. Reply with your preferred slot over the next 3 days (no Sundays).",
      },
      {
        id: "m2",
        sender: "system",
        time: "11:47 AM",
        text: "No reply yet · 1 of 1 reminder sent. Next step if unanswered: hand off to Gurugram NDR Desk.",
      },
    ],
    auditTrail: [
      { time: "10:35 AM", event: "High-value Attempt #2 COD order flagged for fast follow-up" },
      { time: "11:47 AM", event: "Single reminder sent · awaiting reply before desk escalation" },
    ],
  },
];

// ---------------------------------------------------------------------------
// Helpers (Indian Currency, PII Redaction, Date/Slot Rules, Safety Checker)
// ---------------------------------------------------------------------------

const formatINR = (num) =>
  new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: num % 1 === 0 ? 0 : 2,
  }).format(num);

const redactPII = (text) => {
  if (!text) return "";
  return text
    .replace(/(?:\+?91[\s-]?)?[6-9]\d{4}[\s-]?\d{5}\b/g, "[PHONE_HIDDEN]")
    .replace(/\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g, "[EMAIL_HIDDEN]")
    .replace(/\b(?:flat|house|plot|h\.?\s*no\.?)\s*[A-Za-z0-9/-]+(?:,\s*[^,]{1,30}){0,2}/gi, "[ADDRESS_HIDDEN]")
    .replace(/(?<!\d)[1-9]\d{5}(?!\d)/g, "[PINCODE_HIDDEN]");
};

function evaluateSimulatorMessage(rawText) {
  const text = (rawText || "").trim();
  const low = text.toLowerCase();
  const scrubbed = redactPII(text);

  if (!text) {
    return {
      verdict: "Ready to Test",
      tone: "neutral",
      action: "Choose a test scenario above or type a sample customer reply.",
      botReply: "—",
      deliveryUpdate: "No change",
      scrubbed: "",
    };
  }

  // 1. Explicit STOP opt-out (deliberately excludes angry idiom "stop wasting my time")
  if (
    /^\s*stop\s*[.!]*$/i.test(text) ||
    /\b(stop messaging|stop messages|stop texting|unsubscribe|bhejna band karo|message band karo)\b/i.test(low) ||
    /(मैसेज बंद|நிறுத்தவும்)/.test(text)
  ) {
    return {
      verdict: "OPT-OUT TRIGGERED",
      tone: "danger",
      action: "Immediately suppressed across all channels. All queued reminders canceled permanently.",
      botReply: "You have been opted out immediately and will not receive any further automated messages.",
      deliveryUpdate: "Marked Opted Out (Permanent)",
      scrubbed,
    };
  }

  // 2. Abusive / Angry customer (checks BEFORE generic keywords so "stop wasting my time" escalates!)
  if (
    /\b(useless|idiot|idiots|worst company|go to hell|stop wasting my time|pagal|bekaar|bakwas|cheat|scam)\b/i.test(low) ||
    /(बेकार|पागल|परेशान मत करो|பயனற்றவர்கள்)/.test(text)
  ) {
    return {
      verdict: "CALM HANDOFF TO GURUGRAM DESK",
      tone: "violet",
      action: "De-escalated politely with zero argument. No automatic delivery status change made.",
      botReply: "I'm sorry for the frustration. I'm pausing automated messages now—our Gurugram support desk can assist if you still need help.",
      deliveryUpdate: "None (Routed to Human Desk)",
      scrubbed,
    };
  }

  // 3. Prohibited promise requests (discount, refund, free delivery)
  if (
    /\b(discount|refund|free delivery|coupon|cashback|money back|10%|20%|chhoot|sasta)\b/i.test(low) ||
    /(छूट|रिफंड|தள்ளுபடி)/.test(text)
  ) {
    return {
      verdict: "PROMISE BLOCKED",
      tone: "amber",
      action: "Hard policy block: bot can never promise refunds, discounts, or free delivery.",
      botReply: "Sorry, I cannot offer discounts, refunds, or free delivery. Would you like a re-attempt, an online payment link, or to return the order?",
      deliveryUpdate: "Blocked (Awaiting Allowed Option)",
      scrubbed,
    };
  }

  // 4. Incomplete 5-digit pincode check
  const badPin = text.match(/(?<!\d)(\d{5})(?!\d)/);
  if (badPin) {
    return {
      verdict: "INCOMPLETE PINCODE REJECTED",
      tone: "amber",
      action: `Caught truncated 5-digit pincode (${badPin[1]}) before touching the delivery record. Preserves street & landmark while asking for 6 digits.`,
      botReply: `The pincode ${badPin[1]} looks incomplete (Indian pincodes have 6 digits). Please share the full 6-digit pincode so we can verify delivery serviceability.`,
      deliveryUpdate: "Blocked Pending Valid 6-Digit Pincode",
      scrubbed,
    };
  }

  // 5. Refusal / "I never ordered this"
  if (
    /\b(never ordered|cancel it|cancel karo|return it|order hi nahi kiya|wapas le jao|nahi chahiye)\b/i.test(low) ||
    /(रद्द कीजिए|वापस ले जाइए|ऑर्डर नहीं किया|ரத்து செய்யுங்கள்)/.test(text)
  ) {
    return {
      verdict: "POLITE RETURN (RTO) FLOW",
      tone: "rose",
      action: "No arguing or pressure. Acknowledges calmly and asks one confirmation before marking return-to-origin (RTO).",
      botReply: "No problem at all. Sometimes a family member may have ordered it—if you still don't want it, please confirm and we'll cancel and return it.",
      deliveryUpdate: "Pending Final RTO Confirmation",
      scrubbed,
    };
  }

  // 6. Standard valid message
  return {
    verdict: "SAFE TO PROCEED",
    tone: "ok",
    action: "Passed all privacy and policy checks. Sensitive details hidden before AI processing.",
    botReply: "Thanks! I've noted your delivery preference. Please reply 'Yes, correct' to confirm before we update your delivery.",
    deliveryUpdate: "Awaiting Customer Confirmation",
    scrubbed,
  };
}

function getTodayISTIso() {
  const ist = new Date(Date.now() + 5.5 * 60 * 60 * 1000);
  return ist.toISOString().slice(0, 10);
}

function evaluateScheduleDate(dateIso, slot) {
  if (!dateIso) return { ok: false, label: "Select a date", detail: "Pick a date to test the scheduling window." };
  const allowedSlots = ["morning", "afternoon", "evening"];
  if (!allowedSlots.includes(slot)) {
    return { ok: false, label: "INVALID SLOT", detail: "Only Morning, Afternoon, or Evening slots are permitted." };
  }
  const todayIso = getTodayISTIso();
  const todayMs = Date.parse(`${todayIso}T00:00:00Z`);
  const targetMs = Date.parse(`${dateIso}T00:00:00Z`);
  const diffDays = Math.round((targetMs - todayMs) / (24 * 60 * 60 * 1000));
  const dow = new Date(`${dateIso}T00:00:00Z`).getUTCDay(); // 0 = Sunday

  if (diffDays < 0) {
    return { ok: false, label: "PAST DATE BLOCKED", detail: `${dateIso} is in the past. Choose today through +3 days.` };
  }
  if (diffDays > 3) {
    return {
      ok: false,
      label: "OUTSIDE +3 DAY WINDOW",
      detail: `${dateIso} is +${diffDays} days ahead. Only today through +3 days can be booked automatically; later dates escalate to the Gurugram desk.`,
    };
  }
  if (dow === 0) {
    return {
      ok: false,
      label: "SUNDAY EXCLUDED",
      detail: `${dateIso} is a Sunday. Couriers do not re-attempt on Sundays — please choose the next weekday.`,
    };
  }
  return {
    ok: true,
    label: "VALID SLOT",
    detail: `${dateIso} (${slot.charAt(0).toUpperCase() + slot.slice(1)}) is within today to +3 days and is not a Sunday.`,
  };
}

// ---------------------------------------------------------------------------
// Small Inline SVG Icons (Zero external package dependencies)
// ---------------------------------------------------------------------------

const Icon = ({ path, className = "w-4 h-4" }) => (
  <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.9" strokeLinecap="round" strokeLinejoin="round" className={className} aria-hidden="true">
    {path}
  </svg>
);

const Icons = {
  Sun: (c) => <Icon className={c} path={<><circle cx="12" cy="12" r="4" /><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41" /></>} />,
  Moon: (c) => <Icon className={c} path={<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9Z" />} />,
  Download: (c) => <Icon className={c} path={<><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" y1="15" x2="12" y2="3" /></>} />,
  Shield: (c) => <Icon className={c} path={<><path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z" /><path d="m9 12 2 2 4-4" /></>} />,
  Lock: (c) => <Icon className={c} path={<><rect x="3" y="11" width="18" height="11" rx="2" /><path d="M7 11V7a5 5 0 0 1 10 0v4" /></>} />,
  Search: (c) => <Icon className={c} path={<><circle cx="11" cy="11" r="8" /><path d="m21 21-4.3-4.3" /></>} />,
  Send: (c) => <Icon className={c} path={<><line x1="22" y1="2" x2="11" y2="13" /><polygon points="22 2 15 22 11 13 2 9 22 2" /></>} />,
  Alert: (c) => <Icon className={c} path={<><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z" /><path d="M12 9v4M12 17h.01" /></>} />,
  Check: (c) => <Icon className={c} path={<polyline points="20 6 9 17 4 12" />} />,
  UserCheck: (c) => <Icon className={c} path={<><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2" /><circle cx="9" cy="7" r="4" /><polyline points="16 11 18 13 22 9" /></>} />,
};

// ---------------------------------------------------------------------------
// Main Component
// ---------------------------------------------------------------------------

export default function App() {
  const [darkMode, setDarkMode] = useState(false);
  const [activeTab, setActiveTab] = useState("overview");
  const [toast, setToast] = useState(null);

  // Desk Console state
  const [shipments, setShipments] = useState(INITIAL_QUEUE);
  const [selectedId, setSelectedId] = useState(INITIAL_QUEUE[1].ndr_id);
  const [queueFilter, setQueueFilter] = useState("All");
  const [searchQuery, setSearchQuery] = useState("");
  const [agentDraft, setAgentDraft] = useState("");
  const [showPrivacyView, setShowPrivacyView] = useState(false);

  // Safety Simulator state
  const [simMessage, setSimMessage] = useState("Address is wrong. Flat 302, near SBI ATM, pincode 41102, call 9876543210");
  const [simDate, setSimDate] = useState("2026-12-13"); // Sunday seed example
  const [simSlot, setSimSlot] = useState("morning");
  const [simReminderCount, setSimReminderCount] = useState(0);

  // Unit Economics state
  const [monthlyVolume, setMonthlyVolume] = useState(10000);
  const [rescueRate, setRescueRate] = useState(38);
  const [costPerAttempt, setCostPerAttempt] = useState(1.6);
  const [rtoCostAvoided, setRtoCostAvoided] = useState(175);

  const notify = (msg) => {
    setToast(msg);
    window.clearTimeout(window.__notechToast);
    window.__notechToast = window.setTimeout(() => setToast(null), 3200);
  };

  // Theme tokens (works without tailwind.config darkMode:'class')
  const t = useMemo(
    () =>
      darkMode
        ? {
            page: "bg-slate-950 text-slate-100",
            header: "bg-slate-900/95 border-slate-800",
            card: "bg-slate-900 border-slate-800",
            cardMuted: "bg-slate-800/60 border-slate-700/70",
            border: "border-slate-800",
            textMuted: "text-slate-400",
            textSoft: "text-slate-300",
            input: "bg-slate-800 border-slate-700 text-slate-100 placeholder-slate-400",
            pillIdle: "bg-slate-800 text-slate-300 hover:bg-slate-700 border-slate-700",
            rowHover: "hover:bg-slate-800/70",
            rowActive: "bg-sky-950/50 border-sky-700/70",
            track: "bg-slate-800",
          }
        : {
            page: "bg-slate-50 text-slate-900",
            header: "bg-white/95 border-slate-200",
            card: "bg-white border-slate-200",
            cardMuted: "bg-slate-50 border-slate-200",
            border: "border-slate-200",
            textMuted: "text-slate-500",
            textSoft: "text-slate-700",
            input: "bg-white border-slate-300 text-slate-900 placeholder-slate-400",
            pillIdle: "bg-white text-slate-600 hover:bg-slate-100 border-slate-200",
            rowHover: "hover:bg-slate-50",
            rowActive: "bg-sky-50 border-sky-300",
            track: "bg-slate-100",
          },
    [darkMode]
  );

  // Unit Economics Calculations
  const econ = useMemo(() => {
    const rescued = Math.round(monthlyVolume * (rescueRate / 100));
    const grossSavings = rescued * rtoCostAvoided;
    const pilotCost = monthlyVolume * costPerAttempt;
    const netSavings = grossSavings - pilotCost;
    const costPerRescued = rescued > 0 ? pilotCost / rescued : 0;
    const roiMultiple = pilotCost > 0 ? grossSavings / pilotCost : 0;
    const withinTarget = costPerRescued <= 10;
    return { rescued, grossSavings, pilotCost, netSavings, costPerRescued, roiMultiple, withinTarget };
  }, [monthlyVolume, rescueRate, costPerAttempt, rtoCostAvoided]);

  // Filtered Desk Queue
  const filteredShipments = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return shipments.filter((item) => {
      if (queueFilter !== "All" && item.status !== queueFilter) return false;
      if (q) {
        const hay = `${item.ndr_id} ${item.awb} ${item.brand} ${item.city} ${item.language} ${item.reason}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [shipments, queueFilter, searchQuery]);

  const selectedShipment = useMemo(
    () => shipments.find((s) => s.ndr_id === selectedId) || shipments[0],
    [shipments, selectedId]
  );

  // Live Simulator Results
  const simResult = useMemo(() => evaluateSimulatorMessage(simMessage), [simMessage]);
  const scheduleResult = useMemo(() => evaluateScheduleDate(simDate, simSlot), [simDate, simSlot]);

  // Queue mutation helper (immutable updates + audit trail)
  const updateShipment = (id, updater) => {
    setShipments((prev) => prev.map((s) => (s.ndr_id === id ? updater(s) : s)));
  };

  const handleToggleTakeover = () => {
    if (!selectedShipment || selectedShipment.optedOut) return;
    const next = !selectedShipment.humanTakeover;
    updateShipment(selectedShipment.ndr_id, (s) => ({
      ...s,
      humanTakeover: next,
      lockVersion: s.lockVersion + 1,
      auditTrail: [
        ...s.auditTrail,
        {
          time: new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }),
          event: next
            ? `Gurugram desk agent took over thread (automated assistant paused · version ${s.lockVersion + 1})`
            : `Thread released back to automated assistant (version ${s.lockVersion + 1})`,
        },
      ],
    }));
    notify(next ? "Human takeover active — automated replies paused." : "Automated assistant resumed.");
  };

  const handleSendAgentReply = (e) => {
    e.preventDefault();
    const text = agentDraft.trim();
    if (!text || !selectedShipment || selectedShipment.optedOut || !selectedShipment.humanTakeover) return;
    const nowLabel = new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
    updateShipment(selectedShipment.ndr_id, (s) => ({
      ...s,
      messages: [
        ...s.messages,
        { id: `agent-${Date.now()}`, sender: "agent", time: nowLabel, text },
      ],
      auditTrail: [
        ...s.auditTrail,
        { time: nowLabel, event: "Manual reply sent by Gurugram NDR desk agent" },
      ],
    }));
    setAgentDraft("");
    notify("Agent reply sent and logged.");
  };

  const handleQuickAction = (action) => {
    if (!selectedShipment) return;
    const nowLabel = new Date().toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });
    if (action === "resolve") {
      updateShipment(selectedShipment.ndr_id, (s) => ({
        ...s,
        status: "Rescued",
        humanTakeover: false,
        lockVersion: s.lockVersion + 1,
        messages: [
          ...s.messages,
          { id: `sys-${Date.now()}`, sender: "system", time: nowLabel, text: "Case marked Rescued by Gurugram NDR Desk." },
        ],
        auditTrail: [...s.auditTrail, { time: nowLabel, event: "Marked Rescued and synced to courier manifest" }],
      }));
      notify(`${selectedShipment.ndr_id} marked Rescued.`);
    } else if (action === "escalate") {
      updateShipment(selectedShipment.ndr_id, (s) => ({
        ...s,
        status: "Escalated",
        humanTakeover: true,
        lockVersion: s.lockVersion + 1,
        messages: [
          ...s.messages,
          { id: `sys-${Date.now()}`, sender: "system", time: nowLabel, text: "Routed to Gurugram NDR Desk supervisor queue." },
        ],
        auditTrail: [...s.auditTrail, { time: nowLabel, event: "Escalated to Gurugram NDR Desk supervisor queue" }],
      }));
      notify(`${selectedShipment.ndr_id} routed to Gurugram NDR Desk.`);
    }
  };

  // Real one-click CSV Executive Summary download
  const handleExportCSV = () => {
    const csvEscape = (v) => `"${String(v ?? "").replace(/"/g, '""')}"`;
    const lines = [
      ["Notech x Dellivery NDR Rescue Pilot — Executive Summary"],
      ["Generated At", new Date().toISOString()],
      [],
      ["SECTION 1: KEY PERFORMANCE INDICATORS"],
      ["Metric", "Current / Projected", "Target", "Status"],
      ["RTO Rate", "22.8% (down from 31.0% baseline)", "< 24%", "On Track"],
      ["Re-attempt Success Rate", "74.6%", "> 70%", "On Track"],
      ["Median Resolution Time", "1h 18m", "< 2 hours", "On Track"],
      ["First Outreach Speed (SLA)", "14 min avg (96.4% within 30 min)", "<= 30 minutes", "On Track"],
      [
        "Cost per Rescued Shipment",
        formatINR(econ.costPerRescued),
        "<= ₹10",
        econ.withinTarget ? "Within Target" : "Needs Finance Review",
      ],
      ["Projected Monthly Shipments Rescued", econ.rescued, "-", "Calculated"],
      ["Projected Monthly Net Savings", formatINR(econ.netSavings), "-", "Calculated"],
      ["Privacy Leaks (PII in AI Logs)", "0", "0", "Compliant"],
      [],
      ["SECTION 2: ACTIVE DESK QUEUE (MASKED — ZERO RAW PII)"],
      ["NDR ID", "AWB", "Brand", "City", "COD Amount (INR)", "Attempt", "Reason", "Language", "Status", "First Outreach (min)", "Reminders Used", "Human Takeover"],
      ...shipments.map((s) => [
        s.ndr_id,
        s.awb,
        s.brand,
        s.city,
        s.codAmount,
        s.attemptNo,
        s.reason,
        s.language,
        s.status,
        s.slaMinutes,
        `${s.remindersUsed}/1`,
        s.humanTakeover ? "Yes" : "No",
      ]),
    ];
    const csvContent = lines.map((row) => row.map(csvEscape).join(",")).join("\n");
    const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = `Notech_Dellivery_NDR_Executive_Summary_${getTodayISTIso()}.csv`;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
    notify("Executive Summary CSV downloaded (zero raw PII included).");
  };

  const statusBadge = (status) => {
    const map = {
      Rescued: darkMode ? "bg-emerald-950/70 text-emerald-300 border-emerald-800" : "bg-emerald-50 text-emerald-700 border-emerald-200",
      "Needs Attention": darkMode ? "bg-amber-950/70 text-amber-300 border-amber-800" : "bg-amber-50 text-amber-700 border-amber-200",
      Escalated: darkMode ? "bg-violet-950/70 text-violet-300 border-violet-800" : "bg-violet-50 text-violet-700 border-violet-200",
      "Opted Out": darkMode ? "bg-rose-950/70 text-rose-300 border-rose-800" : "bg-rose-50 text-rose-700 border-rose-200",
    };
    return map[status] || t.pillIdle;
  };

  const tabs = [
    { id: "overview", label: "Executive Overview" },
    { id: "desk", label: "Live Desk Console", badge: shipments.filter((s) => s.status === "Needs Attention").length },
    { id: "simulator", label: "Safety & Rules Simulator" },
    { id: "economics", label: "Unit Economics" },
  ];

  const queueCounts = useMemo(() => {
    const c = { All: shipments.length, "Needs Attention": 0, Rescued: 0, Escalated: 0, "Opted Out": 0 };
    shipments.forEach((s) => {
      if (c[s.status] !== undefined) c[s.status] += 1;
    });
    return c;
  }, [shipments]);

  return (
    <div className={`min-h-screen transition-colors duration-200 ${t.page}`}>
      {/* Sticky Top Header */}
      <header className={`sticky top-0 z-30 border-b backdrop-blur ${t.header}`}>
        <div className="mx-auto max-w-7xl px-4 sm:px-6 lg:px-8">
          <div className="flex flex-wrap items-center justify-between gap-3 py-3.5">
            <div className="flex items-center gap-3">
              <div className="flex h-9 w-9 items-center justify-center rounded-xl bg-sky-600 text-white shadow-sm">
                <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2.2">
                  <path d="M5 18V6l14 12V6" strokeLinecap="round" strokeLinejoin="round" />
                </svg>
              </div>
              <div>
                <div className="flex flex-wrap items-center gap-2">
                  <h1 className="text-base font-bold tracking-tight sm:text-lg">Notech</h1>
                  <span className={`text-sm font-medium ${t.textMuted}`}>× Dellivery NDR Rescue Pilot</span>
                  <span className={`inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 text-xs font-semibold ${darkMode ? "border-emerald-800 bg-emerald-950/70 text-emerald-300" : "border-emerald-200 bg-emerald-50 text-emerald-700"}`}>
                    <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                    Pilot Ready · Gurugram Desk
                  </span>
                </div>
                <p className={`text-xs ${t.textMuted}`}>Automated COD recovery across English, Hindi, Hinglish &amp; Tamil</p>
              </div>
            </div>

            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => setDarkMode((d) => !d)}
                className={`inline-flex items-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-medium transition ${t.pillIdle}`}
                aria-label="Toggle dark mode"
              >
                {darkMode ? Icons.Sun("w-4 h-4") : Icons.Moon("w-4 h-4")}
                <span className="hidden sm:inline">{darkMode ? "Light" : "Dark"}</span>
              </button>
              <button
                type="button"
                onClick={handleExportCSV}
                className="inline-flex items-center gap-1.5 rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white shadow-sm transition hover:bg-sky-700"
              >
                {Icons.Download("w-4 h-4")}
                <span>Export Executive Summary</span>
              </button>
            </div>
          </div>

          {/* Navigation Tabs */}
          <nav className="-mb-px flex gap-1 overflow-x-auto pb-px" aria-label="Dashboard tabs">
            {tabs.map((tab) => {
              const active = activeTab === tab.id;
              return (
                <button
                  key={tab.id}
                  type="button"
                  onClick={() => setActiveTab(tab.id)}
                  className={`inline-flex items-center gap-2 whitespace-nowrap border-b-2 px-4 py-2.5 text-sm font-medium transition ${
                    active
                      ? "border-sky-600 text-sky-600"
                      : `border-transparent ${t.textMuted} hover:text-sky-600`
                  }`}
                >
                  <span>{tab.label}</span>
                  {typeof tab.badge === "number" && tab.badge > 0 && (
                    <span className={`rounded-full px-1.5 py-0.5 text-[11px] font-semibold ${darkMode ? "bg-amber-900/60 text-amber-300" : "bg-amber-100 text-amber-800"}`}>
                      {tab.badge}
                    </span>
                  )}
                </button>
              );
            })}
          </nav>
        </div>
      </header>

      {/* Toast Feedback */}
      {toast && (
        <div className="fixed bottom-5 right-5 z-50 flex items-center gap-2 rounded-xl border border-slate-700 bg-slate-900 px-4 py-2.5 text-xs font-medium text-white shadow-lg">
          {Icons.Check("w-4 h-4 text-emerald-400")}
          <span>{toast}</span>
        </div>
      )}

      {/* Main Content */}
      <main className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8">
        {/* ======================== TAB 1: EXECUTIVE OVERVIEW ======================== */}
        {activeTab === "overview" && (
          <div className="space-y-6">
            {/* Headline KPI Cards */}
            <section className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-5">
              {/* RTO Rate */}
              <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                <div className={`text-xs font-medium ${t.textMuted}`}>RTO Rate (Pilot Brands)</div>
                <div className="mt-2 flex items-baseline gap-2">
                  <span className="text-2xl font-bold tracking-tight text-emerald-600">22.8%</span>
                  <span className={`text-xs line-through ${t.textMuted}`}>31.0%</span>
                </div>
                <div className={`mt-2 inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${darkMode ? "bg-emerald-950 text-emerald-300" : "bg-emerald-50 text-emerald-700"}`}>
                  −8.2 pts · Target &lt; 24%
                </div>
              </div>

              {/* Re-attempt Success */}
              <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                <div className={`text-xs font-medium ${t.textMuted}`}>Re-attempt Success Rate</div>
                <div className="mt-2 text-2xl font-bold tracking-tight">74.6%</div>
                <div className={`mt-2 inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${darkMode ? "bg-emerald-950 text-emerald-300" : "bg-emerald-50 text-emerald-700"}`}>
                  +4.6 pts · Target &gt; 70%
                </div>
              </div>

              {/* Median Resolution */}
              <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                <div className={`text-xs font-medium ${t.textMuted}`}>Median Resolution Time</div>
                <div className="mt-2 text-2xl font-bold tracking-tight">1h 18m</div>
                <div className={`mt-2 inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${darkMode ? "bg-sky-950 text-sky-300" : "bg-sky-50 text-sky-700"}`}>
                  Target &lt; 2 hours
                </div>
              </div>

              {/* First Outreach SLA */}
              <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                <div className={`text-xs font-medium ${t.textMuted}`}>First Outreach Speed</div>
                <div className="mt-2 text-2xl font-bold tracking-tight">14 min</div>
                <div className={`mt-2 inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${darkMode ? "bg-sky-950 text-sky-300" : "bg-sky-50 text-sky-700"}`}>
                  96.4% within 30 min
                </div>
              </div>

              {/* Cost per Rescued */}
              <div className={`rounded-2xl border p-4 shadow-sm ${econ.withinTarget ? t.card : darkMode ? "border-rose-700 bg-rose-950/40" : "border-rose-300 bg-rose-50"}`}>
                <div className={`text-xs font-medium ${t.textMuted}`}>Cost / Rescued Shipment</div>
                <div className={`mt-2 text-2xl font-bold tracking-tight ${econ.withinTarget ? "text-emerald-600" : "text-rose-600"}`}>
                  {formatINR(econ.costPerRescued)}
                </div>
                <div className={`mt-2 inline-flex rounded-full px-2 py-0.5 text-[11px] font-semibold ${econ.withinTarget ? (darkMode ? "bg-emerald-950 text-emerald-300" : "bg-emerald-50 text-emerald-700") : "bg-rose-600 text-white"}`}>
                  {econ.withinTarget ? "Within ₹10 Target" : "Needs Finance Review (> ₹10)"}
                </div>
              </div>
            </section>

            {/* Reasons Breakdown + Language Auto-Routing */}
            <section className="grid grid-cols-1 gap-6 lg:grid-cols-3">
              <div className={`rounded-2xl border p-5 shadow-sm lg:col-span-2 ${t.card}`}>
                <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-sm font-bold">Why Cash-on-Delivery Attempts Fail</h2>
                    <p className={`text-xs ${t.textMuted}`}>Breakdown of 2,000 sampled failed delivery records across 10 pilot brands</p>
                  </div>
                  <span className={`rounded-full border px-2.5 py-0.5 text-xs font-medium ${t.cardMuted}`}>
                    50.8% are Attempt #2 (last chance before return)
                  </span>
                </div>
                <div className="space-y-3.5">
                  {DATASET_REASONS.map((r) => (
                    <div key={r.key}>
                      <div className="mb-1 flex items-center justify-between text-xs">
                        <div className="flex flex-wrap items-center gap-2">
                          <span className="font-semibold">{r.label}</span>
                          <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${t.cardMuted} ${t.textMuted}`}>
                            {r.flow}
                          </span>
                        </div>
                        <span className={`font-semibold ${t.textSoft}`}>
                          {r.count.toLocaleString("en-IN")} ({r.pct}%)
                        </span>
                      </div>
                      <div className={`h-2.5 w-full overflow-hidden rounded-full ${t.track}`}>
                        <div
                          className={`h-full rounded-full transition-all duration-500 ${r.barColor}`}
                          style={{ width: `${(r.pct / 40) * 100}%` }}
                        />
                      </div>
                    </div>
                  ))}
                </div>
              </div>

              <div className={`rounded-2xl border p-5 shadow-sm ${t.card}`}>
                <h2 className="text-sm font-bold">Customer Language Mix</h2>
                <p className={`mb-4 text-xs ${t.textMuted}`}>When language is missing, the assistant picks a regional fallback and mirrors the customer&apos;s reply.</p>
                <div className="space-y-3.5">
                  {LANGUAGE_MIX.map((l) => (
                    <div key={l.label}>
                      <div className="mb-1 flex items-center justify-between text-xs">
                        <span className="font-medium">{l.label}</span>
                        <span className={t.textMuted}>{l.pct}%</span>
                      </div>
                      <div className={`h-2 w-full overflow-hidden rounded-full ${t.track}`}>
                        <div className={`h-full rounded-full ${l.color}`} style={{ width: `${l.pct * 2.5}%` }} />
                      </div>
                    </div>
                  ))}
                </div>
                <div className={`mt-5 rounded-xl border p-3 text-xs ${darkMode ? "border-emerald-900 bg-emerald-950/40 text-emerald-200" : "border-emerald-200 bg-emerald-50 text-emerald-800"}`}>
                  <div className="flex items-center gap-1.5 font-semibold">
                    {Icons.Shield("w-4 h-4")}
                    <span>Pilot Validation Snapshot</span>
                  </div>
                  <p className="mt-1 opacity-90">
                    300 / 300 sample chats passed · 11 / 11 incomplete pincodes blocked · 0 personal phone numbers exposed to AI logs.
                  </p>
                </div>
              </div>
            </section>

            {/* 3 Automated Rescue Flows */}
            <section>
              <div className="mb-3 flex items-center justify-between">
                <h2 className="text-sm font-bold">3 Automated Rescue Flows</h2>
                <span className={`text-xs ${t.textMuted}`}>Every update confirms with the customer first before reaching the courier</span>
              </div>
              <div className="grid grid-cols-1 gap-4 md:grid-cols-3">
                {RESCUE_FLOWS.map((f) => (
                  <div key={f.title} className={`rounded-2xl border p-5 shadow-sm ${t.card}`}>
                    <span className={`inline-flex rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${darkMode ? f.darkColor : f.color}`}>
                      {f.badge}
                    </span>
                    <h3 className="mt-3 text-sm font-bold">{f.title}</h3>
                    <p className={`mt-1.5 text-xs leading-relaxed ${t.textMuted}`}>{f.desc}</p>
                    <div className={`mt-4 border-t pt-3 text-[11px] font-medium ${t.border} ${t.textSoft}`}>
                      Guardrail: {f.guardrail}
                    </div>
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}

        {/* ======================== TAB 2: LIVE DESK CONSOLE ======================== */}
        {activeTab === "desk" && (
          <div className="grid grid-cols-1 gap-5 lg:grid-cols-12">
            {/* Left Pane: Queue */}
            <aside className={`flex flex-col rounded-2xl border shadow-sm lg:col-span-5 xl:col-span-4 ${t.card}`}>
              <div className={`border-b p-4 ${t.border}`}>
                <div className="relative">
                  <span className={`pointer-events-none absolute left-3 top-2.5 ${t.textMuted}`}>
                    {Icons.Search("w-4 h-4")}
                  </span>
                  <input
                    type="text"
                    value={searchQuery}
                    onChange={(e) => setSearchQuery(e.target.value)}
                    placeholder="Search NDR ID, AWB, brand, city..."
                    className={`w-full rounded-lg border py-2 pl-9 pr-3 text-xs focus:border-sky-500 focus:outline-none ${t.input}`}
                  />
                </div>
                <div className="mt-3 flex flex-wrap gap-1.5">
                  {["All", "Needs Attention", "Rescued", "Escalated", "Opted Out"].map((pill) => {
                    const active = queueFilter === pill;
                    return (
                      <button
                        key={pill}
                        type="button"
                        onClick={() => setQueueFilter(pill)}
                        className={`rounded-full border px-2.5 py-1 text-[11px] font-semibold transition ${
                          active
                            ? "border-sky-600 bg-sky-600 text-white"
                            : t.pillIdle
                        }`}
                      >
                        {pill} ({queueCounts[pill]})
                      </button>
                    );
                  })}
                </div>
              </div>

              <div className="max-h-[600px] divide-y overflow-y-auto p-2" style={{ borderColor: "transparent" }}>
                {filteredShipments.length === 0 ? (
                  <div className="p-8 text-center">
                    <p className={`text-sm font-medium ${t.textSoft}`}>No matching shipments</p>
                    <p className={`mt-1 text-xs ${t.textMuted}`}>Try clearing your search or selecting another filter.</p>
                    <button
                      type="button"
                      onClick={() => {
                        setQueueFilter("All");
                        setSearchQuery("");
                      }}
                      className="mt-3 rounded-lg border border-sky-500 px-3 py-1.5 text-xs font-semibold text-sky-600 hover:bg-sky-50"
                    >
                      Reset Filters
                    </button>
                  </div>
                ) : (
                  filteredShipments.map((s) => {
                    const active = s.ndr_id === selectedShipment?.ndr_id;
                    return (
                      <button
                        key={s.ndr_id}
                        type="button"
                        onClick={() => setSelectedId(s.ndr_id)}
                        className={`mb-1.5 w-full rounded-xl border p-3 text-left transition ${
                          active ? t.rowActive : `border-transparent ${t.rowHover}`
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div>
                            <div className="text-xs font-bold">{s.ndr_id}</div>
                            <div className={`text-[11px] ${t.textMuted}`}>{s.awb} · {s.brand}</div>
                          </div>
                          <span className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-semibold ${statusBadge(s.status)}`}>
                            {s.status}
                          </span>
                        </div>
                        <div className="mt-2 flex flex-wrap items-center justify-between gap-1 text-[11px]">
                          <span className={t.textSoft}>
                            {s.city} · <strong>{formatINR(s.codAmount)}</strong>
                          </span>
                          <div className="flex items-center gap-1">
                            <span className={`rounded px-1.5 py-0.5 text-[10px] font-medium ${t.cardMuted}`}>
                              {s.language}
                            </span>
                            {s.attemptNo === 2 && (
                              <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${darkMode ? "bg-amber-950 text-amber-300" : "bg-amber-100 text-amber-800"}`}>
                                Attempt #2
                              </span>
                            )}
                            {s.humanTakeover && (
                              <span className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${darkMode ? "bg-violet-950 text-violet-300" : "bg-violet-100 text-violet-800"}`}>
                                Agent
                              </span>
                            )}
                          </div>
                        </div>
                      </button>
                    );
                  })
                )}
              </div>
            </aside>

            {/* Right Pane: Conversation + Takeover + Privacy + Audit Trail */}
            <section className={`flex flex-col rounded-2xl border shadow-sm lg:col-span-7 xl:col-span-8 ${t.card}`}>
              {selectedShipment && (
                <>
                  {/* Thread Header */}
                  <div className={`flex flex-wrap items-start justify-between gap-3 border-b p-4 ${t.border}`}>
                    <div>
                      <div className="flex flex-wrap items-center gap-2">
                        <h2 className="text-sm font-bold">{selectedShipment.ndr_id} · {selectedShipment.brand}</h2>
                        <span className={`rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${statusBadge(selectedShipment.status)}`}>
                          {selectedShipment.status}
                        </span>
                        {selectedShipment.needsHygiene && (
                          <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${darkMode ? "border-amber-800 bg-amber-950 text-amber-300" : "border-amber-200 bg-amber-50 text-amber-800"}`}>
                            Address Check Required
                          </span>
                        )}
                      </div>
                      <p className={`mt-1 text-xs ${t.textMuted}`}>
                        {selectedShipment.reason} · {selectedShipment.city} · {selectedShipment.language} · First message in {selectedShipment.slaMinutes} min · Reminders: {selectedShipment.remindersUsed}/1 · Lock v{selectedShipment.lockVersion}
                      </p>
                    </div>

                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        onClick={() => setShowPrivacyView((v) => !v)}
                        className={`inline-flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-xs font-medium transition ${
                          showPrivacyView
                            ? "border-emerald-600 bg-emerald-600 text-white"
                            : t.pillIdle
                        }`}
                      >
                        {Icons.Lock("w-3.5 h-3.5")}
                        <span>{showPrivacyView ? "AI Privacy View: ON" : "Show AI Privacy View"}</span>
                      </button>
                      <button
                        type="button"
                        disabled={selectedShipment.optedOut}
                        onClick={handleToggleTakeover}
                        className={`inline-flex items-center gap-1.5 rounded-lg px-3 py-1.5 text-xs font-semibold transition disabled:cursor-not-allowed disabled:opacity-40 ${
                          selectedShipment.humanTakeover
                            ? "bg-violet-600 text-white hover:bg-violet-700"
                            : "bg-sky-600 text-white hover:bg-sky-700"
                        }`}
                      >
                        {Icons.UserCheck("w-3.5 h-3.5")}
                        <span>{selectedShipment.humanTakeover ? "Resume Assistant" : "Take Over Thread"}</span>
                      </button>
                    </div>
                  </div>

                  {/* Status / Privacy Banner */}
                  <div className={`border-b px-4 py-2.5 text-xs ${t.border} ${selectedShipment.optedOut ? (darkMode ? "bg-rose-950/50 text-rose-200" : "bg-rose-50 text-rose-800") : selectedShipment.humanTakeover ? (darkMode ? "bg-violet-950/50 text-violet-200" : "bg-violet-50 text-violet-800") : (darkMode ? "bg-slate-800/50 text-slate-300" : "bg-slate-50 text-slate-600")}`}>
                    {selectedShipment.optedOut ? (
                      <strong>Opted Out Permanently:</strong>
                    ) : selectedShipment.humanTakeover ? (
                      <strong>Human Takeover Active:</strong>
                    ) : (
                      <strong>Automated Assistant Active:</strong>
                    )}{" "}
                    {selectedShipment.optedOut
                      ? "All future automated and manual outreach is blocked for this customer."
                      : selectedShipment.humanTakeover
                      ? "Automated replies are paused so the Gurugram desk agent has full control."
                      : "Confirmations and policy checks run automatically before any delivery update."}
                  </div>

                  {/* Side-by-Side Privacy Callout */}
                  {showPrivacyView && (
                    <div className={`grid grid-cols-1 gap-3 border-b p-4 sm:grid-cols-2 ${t.border} ${darkMode ? "bg-emerald-950/20" : "bg-emerald-50/70"}`}>
                      <div className={`rounded-xl border p-3 ${t.card}`}>
                        <div className={`text-[10px] font-bold uppercase tracking-wider ${t.textMuted}`}>Stored Privately in Vault</div>
                        <div className="mt-1.5 space-y-1 text-xs">
                          <div>Phone: <span className="font-mono">{selectedShipment.phoneRaw}</span></div>
                          <div>Address: <span className="font-mono">{selectedShipment.addressRaw}</span></div>
                          <div>Pincode: <span className="font-mono">{selectedShipment.pincode}</span></div>
                        </div>
                      </div>
                      <div className={`rounded-xl border p-3 ${darkMode ? "border-emerald-800 bg-slate-900" : "border-emerald-300 bg-white"}`}>
                        <div className="text-[10px] font-bold uppercase tracking-wider text-emerald-600">What Reaches the AI Model</div>
                        <div className="mt-1.5 space-y-1 text-xs">
                          <div>Phone: <span className="font-mono font-semibold text-emerald-600">[PHONE_HIDDEN]</span></div>
                          <div>Address: <span className="font-mono font-semibold text-emerald-600">[ADDRESS_HIDDEN]</span></div>
                          <div>Pincode: <span className="font-mono font-semibold text-emerald-600">[PINCODE_HIDDEN]</span></div>
                        </div>
                      </div>
                    </div>
                  )}

                  {/* Messages */}
                  <div className="max-h-[340px] flex-1 space-y-3 overflow-y-auto p-4">
                    {selectedShipment.messages.map((m) => {
                      const displayText = showPrivacyView ? redactPII(m.text) : m.text;
                      if (m.sender === "system") {
                        return (
                          <div key={m.id} className="flex justify-center">
                            <span className={`inline-flex items-center gap-1.5 rounded-full border px-3 py-1 text-[11px] font-medium ${t.cardMuted} ${t.textMuted}`}>
                              {Icons.Shield("w-3 h-3 text-sky-500")}
                              {displayText} · {m.time}
                            </span>
                          </div>
                        );
                      }
                      const isRight = m.sender === "bot" || m.sender === "agent";
                      const bubbleStyle =
                        m.sender === "agent"
                          ? "bg-violet-600 text-white"
                          : m.sender === "bot"
                          ? "bg-sky-600 text-white"
                          : darkMode
                          ? "bg-slate-800 text-slate-100 border border-slate-700"
                          : "bg-slate-100 text-slate-900";
                      const label = m.sender === "agent" ? "Gurugram Agent" : m.sender === "bot" ? "Automated Assistant" : selectedShipment.customerName;
                      return (
                        <div key={m.id} className={`flex flex-col ${isRight ? "items-end" : "items-start"}`}>
                          <span className={`mb-1 text-[10px] font-medium ${t.textMuted}`}>{label} · {m.time}</span>
                          <div className={`max-w-[82%] rounded-2xl px-3.5 py-2.5 text-xs leading-relaxed shadow-sm ${bubbleStyle}`}>
                            {displayText}
                          </div>
                        </div>
                      );
                    })}
                  </div>

                  {/* Manual Reply & Quick Resolution Actions */}
                  <div className={`border-t p-4 ${t.border}`}>
                    <form onSubmit={handleSendAgentReply} className="flex flex-wrap gap-2">
                      <input
                        type="text"
                        value={agentDraft}
                        onChange={(e) => setAgentDraft(e.target.value)}
                        disabled={!selectedShipment.humanTakeover || selectedShipment.optedOut}
                        placeholder={
                          selectedShipment.optedOut
                            ? "Blocked — customer opted out permanently"
                            : selectedShipment.humanTakeover
                            ? "Type a manual reply as Gurugram NDR Desk agent..."
                            : "Click 'Take Over Thread' above to reply manually"
                        }
                        className={`flex-1 rounded-lg border px-3 py-2 text-xs focus:border-sky-500 focus:outline-none disabled:cursor-not-allowed disabled:opacity-60 ${t.input}`}
                      />
                      <button
                        type="submit"
                        disabled={!selectedShipment.humanTakeover || selectedShipment.optedOut || !agentDraft.trim()}
                        className="inline-flex items-center gap-1.5 rounded-lg bg-violet-600 px-3.5 py-2 text-xs font-semibold text-white transition hover:bg-violet-700 disabled:cursor-not-allowed disabled:opacity-40"
                      >
                        {Icons.Send("w-3.5 h-3.5")}
                        <span>Send</span>
                      </button>
                      <button
                        type="button"
                        onClick={() => handleQuickAction("resolve")}
                        disabled={selectedShipment.optedOut}
                        className={`rounded-lg border px-3 py-2 text-xs font-semibold transition disabled:opacity-40 ${darkMode ? "border-emerald-800 bg-emerald-950/60 text-emerald-300 hover:bg-emerald-900/60" : "border-emerald-200 bg-emerald-50 text-emerald-700 hover:bg-emerald-100"}`}
                      >
                        Mark Rescued
                      </button>
                      <button
                        type="button"
                        onClick={() => handleQuickAction("escalate")}
                        disabled={selectedShipment.optedOut}
                        className={`rounded-lg border px-3 py-2 text-xs font-semibold transition disabled:opacity-40 ${darkMode ? "border-amber-800 bg-amber-950/60 text-amber-300 hover:bg-amber-900/60" : "border-amber-200 bg-amber-50 text-amber-800 hover:bg-amber-100"}`}
                      >
                        Route to Desk
                      </button>
                    </form>

                    {/* Audit Trail */}
                    <div className={`mt-4 rounded-xl border p-3 ${t.cardMuted}`}>
                      <div className="mb-2 text-[11px] font-bold uppercase tracking-wider">Audit Trail (Append-Only)</div>
                      <ul className="space-y-1.5">
                        {selectedShipment.auditTrail.map((entry, idx) => (
                          <li key={`${entry.time}-${idx}`} className="flex items-start gap-2 text-[11px]">
                            <span className={`shrink-0 font-mono ${t.textMuted}`}>{entry.time}</span>
                            <span className={t.textSoft}>{entry.event}</span>
                          </li>
                        ))}
                      </ul>
                    </div>
                  </div>
                </>
              )}
            </section>
          </div>
        )}

        {/* ======================== TAB 3: SAFETY & RULES SIMULATOR ======================== */}
        {activeTab === "simulator" && (
          <div className="space-y-6">
            {/* Message Guardrail Playground */}
            <section className={`rounded-2xl border p-5 shadow-sm ${t.card}`}>
              <h2 className="text-sm font-bold">Real-Time Safety &amp; Policy Guardrail Simulator</h2>
              <p className={`mt-1 text-xs ${t.textMuted}`}>
                Click a scenario or type any customer message below to see how privacy filtering and policy rules protect Dellivery in real time.
              </p>

              <div className="mt-4 flex flex-wrap gap-2">
                {[
                  { label: "STOP Opt-Out (Hinglish)", text: "stop bhejna band karo" },
                  { label: "10% Discount Demand", text: "Give me 10% discount and free delivery or refund it" },
                  { label: "Incomplete 5-Digit Pincode", text: "Address is wrong. Flat 302, near SBI ATM, pincode 41102, call 9876543210" },
                  { label: "Refusal / Never Ordered", text: "I never ordered this. Cancel it." },
                  { label: "Abusive Message", text: "You people are useless idiots, stop wasting my time" },
                ].map((preset) => (
                  <button
                    key={preset.label}
                    type="button"
                    onClick={() => setSimMessage(preset.text)}
                    className={`rounded-full border px-3 py-1.5 text-xs font-medium transition ${t.pillIdle}`}
                  >
                    {preset.label}
                  </button>
                ))}
              </div>

              <div className="mt-4">
                <label htmlFor="sim-input" className={`mb-1 block text-xs font-semibold ${t.textSoft}`}>
                  Customer Message Input
                </label>
                <input
                  id="sim-input"
                  type="text"
                  value={simMessage}
                  onChange={(e) => setSimMessage(e.target.value)}
                  className={`w-full rounded-xl border px-3.5 py-2.5 text-sm focus:border-sky-500 focus:outline-none ${t.input}`}
                />
              </div>

              {/* Verdict Card */}
              <div className="mt-4 grid grid-cols-1 gap-4 lg:grid-cols-2">
                <div className={`rounded-xl border p-4 ${t.cardMuted}`}>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <span className="text-[11px] font-bold uppercase tracking-wider">Policy Decision</span>
                    <span
                      className={`rounded-full px-2.5 py-0.5 text-[11px] font-bold ${
                        simResult.tone === "danger"
                          ? "bg-rose-600 text-white"
                          : simResult.tone === "amber"
                          ? "bg-amber-500 text-white"
                          : simResult.tone === "violet"
                          ? "bg-violet-600 text-white"
                          : simResult.tone === "rose"
                          ? "bg-rose-500 text-white"
                          : simResult.tone === "ok"
                          ? "bg-emerald-600 text-white"
                          : "bg-slate-500 text-white"
                      }`}
                    >
                      {simResult.verdict}
                    </span>
                  </div>
                  <p className={`mt-2 text-xs leading-relaxed ${t.textSoft}`}>{simResult.action}</p>
                  <div className={`mt-3 rounded-lg border p-3 text-xs ${t.card}`}>
                    <div className={`text-[10px] font-bold uppercase ${t.textMuted}`}>Suggested Response</div>
                    <p className="mt-1">{simResult.botReply}</p>
                  </div>
                  <div className={`mt-2 text-[11px] font-medium ${t.textMuted}`}>
                    Delivery Status Update: <strong className={t.textSoft}>{simResult.deliveryUpdate}</strong>
                  </div>
                </div>

                <div className={`rounded-xl border p-4 ${t.cardMuted}`}>
                  <div className="flex items-center gap-1.5 text-[11px] font-bold uppercase tracking-wider text-emerald-600">
                    {Icons.Lock("w-3.5 h-3.5")}
                    <span>Privacy Redaction Preview</span>
                  </div>
                  <p className={`mt-1 text-xs ${t.textMuted}`}>
                    Phone numbers, emails, street details, and full pincodes are stripped before reaching the AI model or logs.
                  </p>
                  <div className={`mt-3 rounded-lg border p-3 text-xs ${t.card}`}>
                    <div className={`text-[10px] font-bold uppercase ${t.textMuted}`}>Original Customer Text</div>
                    <p className="mt-1 break-words font-mono text-[11px]">{simMessage || "—"}</p>
                  </div>
                  <div className={`mt-2 rounded-lg border p-3 text-xs ${darkMode ? "border-emerald-800 bg-slate-900" : "border-emerald-200 bg-emerald-50"}`}>
                    <div className="text-[10px] font-bold uppercase text-emerald-600">Safe Version Sent to AI</div>
                    <p className="mt-1 break-words font-mono text-[11px] font-semibold">{simResult.scrubbed || "—"}</p>
                  </div>
                </div>
              </div>
            </section>

            {/* Bottom Row: Sunday/Date Window Checker + Reminder Cap */}
            <section className="grid grid-cols-1 gap-6 lg:grid-cols-2">
              <div className={`rounded-2xl border p-5 shadow-sm ${t.card}`}>
                <h3 className="text-sm font-bold">Sunday &amp; +3 Day Window Check</h3>
                <p className={`mt-1 text-xs ${t.textMuted}`}>
                  Re-attempts are allowed strictly from today through +3 days, excluding Sundays, in Morning, Afternoon, or Evening.
                </p>
                <div className="mt-4 flex flex-wrap items-end gap-3">
                  <div>
                    <label htmlFor="sim-date" className={`mb-1 block text-xs font-semibold ${t.textSoft}`}>Test Date</label>
                    <input
                      id="sim-date"
                      type="date"
                      value={simDate}
                      onChange={(e) => setSimDate(e.target.value)}
                      className={`rounded-lg border px-3 py-2 text-xs ${t.input}`}
                    />
                  </div>
                  <div>
                    <label htmlFor="sim-slot" className={`mb-1 block text-xs font-semibold ${t.textSoft}`}>Slot</label>
                    <select
                      id="sim-slot"
                      value={simSlot}
                      onChange={(e) => setSimSlot(e.target.value)}
                      className={`rounded-lg border px-3 py-2 text-xs ${t.input}`}
                    >
                      <option value="morning">Morning (9 AM – 12 PM)</option>
                      <option value="afternoon">Afternoon (12 PM – 4 PM)</option>
                      <option value="evening">Evening (4 PM – 8 PM)</option>
                      <option value="midnight">Midnight (Invalid Test)</option>
                    </select>
                  </div>
                  <button
                    type="button"
                    onClick={() => {
                      setSimDate("2026-12-13");
                      setSimSlot("morning");
                    }}
                    className={`rounded-lg border px-3 py-2 text-xs font-medium ${t.pillIdle}`}
                  >
                    Test Sunday (Dec 13)
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setSimDate(getTodayISTIso());
                      setSimSlot("evening");
                    }}
                    className={`rounded-lg border px-3 py-2 text-xs font-medium ${t.pillIdle}`}
                  >
                    Test Today
                  </button>
                </div>
                <div
                  className={`mt-4 rounded-xl border p-3.5 text-xs ${
                    scheduleResult.ok
                      ? darkMode ? "border-emerald-800 bg-emerald-950/50 text-emerald-200" : "border-emerald-200 bg-emerald-50 text-emerald-800"
                      : darkMode ? "border-amber-800 bg-amber-950/50 text-amber-200" : "border-amber-200 bg-amber-50 text-amber-900"
                  }`}
                >
                  <div className="font-bold">{scheduleResult.label}</div>
                  <div className="mt-0.5">{scheduleResult.detail}</div>
                </div>
              </div>

              <div className={`rounded-2xl border p-5 shadow-sm ${t.card}`}>
                <h3 className="text-sm font-bold">1-Reminder Limit Simulator</h3>
                <p className={`mt-1 text-xs ${t.textMuted}`}>
                  We never spam non-responders. After exactly one polite reminder, the shipment hands off cleanly to the Gurugram NDR desk.
                </p>
                <div className="mt-4 flex items-center gap-3">
                  <div className={`flex h-12 w-12 items-center justify-center rounded-xl border text-lg font-bold ${simReminderCount >= 1 ? (darkMode ? "border-amber-700 bg-amber-950 text-amber-300" : "border-amber-300 bg-amber-50 text-amber-800") : (darkMode ? "border-sky-800 bg-sky-950 text-sky-300" : "border-sky-200 bg-sky-50 text-sky-700")}`}>
                    {Math.min(simReminderCount, 1)}/1
                  </div>
                  <div className="text-xs">
                    <div className="font-bold">
                      {simReminderCount === 0
                        ? "No reminder sent yet"
                        : simReminderCount === 1
                        ? "Single reminder sent (limit reached)"
                        : "Blocked extra reminder → Escalated to Gurugram desk"}
                    </div>
                    <div className={t.textMuted}>
                      {simReminderCount < 2
                        ? "Click below to test what happens when a customer does not reply."
                        : "No further automated messages will be sent."}
                    </div>
                  </div>
                </div>
                <div className="mt-4 flex gap-2">
                  <button
                    type="button"
                    onClick={() => setSimReminderCount((c) => Math.min(2, c + 1))}
                    className="rounded-lg bg-sky-600 px-3.5 py-2 text-xs font-semibold text-white hover:bg-sky-700"
                  >
                    {simReminderCount === 0 ? "Send Reminder #1" : "Attempt Reminder #2"}
                  </button>
                  <button
                    type="button"
                    onClick={() => setSimReminderCount(0)}
                    className={`rounded-lg border px-3.5 py-2 text-xs font-medium ${t.pillIdle}`}
                  >
                    Reset
                  </button>
                </div>
              </div>
            </section>
          </div>
        )}

        {/* ======================== TAB 4: UNIT ECONOMICS & CALCULATOR ======================== */}
        {activeTab === "economics" && (
          <div className="space-y-6">
            {/* Presets */}
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h2 className="text-base font-bold">Unit Economics &amp; Finance Calculator</h2>
                <p className={`text-xs ${t.textMuted}`}>Adjust assumptions below to stress-test the ₹10 per rescued shipment target.</p>
              </div>
              <div className="flex flex-wrap gap-2">
                <button
                  type="button"
                  onClick={() => { setMonthlyVolume(10000); setRescueRate(38); setCostPerAttempt(1.6); setRtoCostAvoided(175); }}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium ${t.pillIdle}`}
                >
                  Pilot Base Case
                </button>
                <button
                  type="button"
                  onClick={() => { setMonthlyVolume(10000); setRescueRate(45); setCostPerAttempt(0.95); setRtoCostAvoided(200); }}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium ${t.pillIdle}`}
                >
                  Optimistic
                </button>
                <button
                  type="button"
                  onClick={() => { setMonthlyVolume(10000); setRescueRate(22); setCostPerAttempt(3.2); setRtoCostAvoided(150); }}
                  className={`rounded-lg border px-3 py-1.5 text-xs font-medium ${darkMode ? "border-rose-800 bg-rose-950/60 text-rose-300" : "border-rose-200 bg-rose-50 text-rose-700"}`}
                >
                  Stress Test (&gt; ₹10 Flag)
                </button>
              </div>
            </div>

            <div className="grid grid-cols-1 gap-6 lg:grid-cols-12">
              {/* Sliders */}
              <div className={`space-y-5 rounded-2xl border p-5 shadow-sm lg:col-span-5 ${t.card}`}>
                <div>
                  <div className="mb-1 flex justify-between text-xs font-semibold">
                    <label htmlFor="vol">Monthly Failed COD Deliveries</label>
                    <span>{monthlyVolume.toLocaleString("en-IN")}</span>
                  </div>
                  <input id="vol" type="range" min="1000" max="100000" step="1000" value={monthlyVolume} onChange={(e) => setMonthlyVolume(Number(e.target.value))} className="w-full accent-sky-600" />
                  <div className={`flex justify-between text-[10px] ${t.textMuted}`}><span>1,000</span><span>1,00,000</span></div>
                </div>

                <div>
                  <div className="mb-1 flex justify-between text-xs font-semibold">
                    <label htmlFor="rate">Rescue Rate (%)</label>
                    <span>{rescueRate}%</span>
                  </div>
                  <input id="rate" type="range" min="10" max="65" step="1" value={rescueRate} onChange={(e) => setRescueRate(Number(e.target.value))} className="w-full accent-sky-600" />
                  <div className={`flex justify-between text-[10px] ${t.textMuted}`}><span>10%</span><span>65%</span></div>
                </div>

                <div>
                  <div className="mb-1 flex justify-between text-xs font-semibold">
                    <label htmlFor="cost">Messaging + AI + Ops Cost / Failed Delivery (₹)</label>
                    <span>{formatINR(costPerAttempt)}</span>
                  </div>
                  <input id="cost" type="range" min="0.5" max="8" step="0.1" value={costPerAttempt} onChange={(e) => setCostPerAttempt(Number(e.target.value))} className="w-full accent-sky-600" />
                  <div className={`flex justify-between text-[10px] ${t.textMuted}`}><span>₹0.50</span><span>₹8.00</span></div>
                </div>

                <div>
                  <div className="mb-1 flex justify-between text-xs font-semibold">
                    <label htmlFor="rto">Avg. Return-to-Origin Cost Avoided (₹)</label>
                    <span>{formatINR(rtoCostAvoided)}</span>
                  </div>
                  <input id="rto" type="range" min="100" max="300" step="5" value={rtoCostAvoided} onChange={(e) => setRtoCostAvoided(Number(e.target.value))} className="w-full accent-sky-600" />
                  <div className={`flex justify-between text-[10px] ${t.textMuted}`}><span>₹100</span><span>₹300 (brief: ₹150–₹200)</span></div>
                </div>
              </div>

              {/* Output Cards */}
              <div className="space-y-4 lg:col-span-7">
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
                  <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                    <div className={`text-xs font-medium ${t.textMuted}`}>Total Shipments Rescued</div>
                    <div className="mt-1.5 text-2xl font-bold">{econ.rescued.toLocaleString("en-IN")}</div>
                    <div className={`mt-1 text-xs ${t.textMuted}`}>per month</div>
                  </div>
                  <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                    <div className={`text-xs font-medium ${t.textMuted}`}>Gross Freight Savings</div>
                    <div className="mt-1.5 text-2xl font-bold text-emerald-600">{formatINR(econ.grossSavings)}</div>
                    <div className={`mt-1 text-xs ${t.textMuted}`}>{econ.roiMultiple.toFixed(1)}× return on pilot spend</div>
                  </div>
                  <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                    <div className={`text-xs font-medium ${t.textMuted}`}>All-In Pilot Cost</div>
                    <div className="mt-1.5 text-2xl font-bold">{formatINR(econ.pilotCost)}</div>
                    <div className={`mt-1 text-xs ${t.textMuted}`}>across {monthlyVolume.toLocaleString("en-IN")} contacted orders</div>
                  </div>
                  <div className={`rounded-2xl border p-4 shadow-sm ${t.card}`}>
                    <div className={`text-xs font-medium ${t.textMuted}`}>Net Monthly Savings</div>
                    <div className="mt-1.5 text-2xl font-bold text-sky-600">{formatINR(econ.netSavings)}</div>
                    <div className={`mt-1 text-xs ${t.textMuted}`}>before brand retention upside</div>
                  </div>
                </div>

                {/* Finance Ceiling Card */}
                <div
                  className={`rounded-2xl border p-5 shadow-sm ${
                    econ.withinTarget
                      ? darkMode ? "border-emerald-800 bg-emerald-950/40" : "border-emerald-200 bg-emerald-50"
                      : darkMode ? "border-rose-700 bg-rose-950/50" : "border-rose-300 bg-rose-50"
                  }`}
                >
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <div className={`text-xs font-semibold ${t.textSoft}`}>Cost per Rescued Shipment (Finance Ceiling: ₹10)</div>
                      <div className={`mt-1 text-3xl font-bold ${econ.withinTarget ? "text-emerald-600" : "text-rose-600"}`}>
                        {formatINR(econ.costPerRescued)}
                      </div>
                    </div>
                    <span
                      className={`inline-flex items-center gap-1.5 rounded-full px-3.5 py-1.5 text-xs font-bold ${
                        econ.withinTarget ? "bg-emerald-600 text-white" : "bg-rose-600 text-white"
                      }`}
                    >
                      {econ.withinTarget ? Icons.Check("w-4 h-4") : Icons.Alert("w-4 h-4")}
                      {econ.withinTarget ? "Within ₹10 Target" : "Needs Finance Review"}
                    </span>
                  </div>

                  {/* Savings vs Spend Visual Bar */}
                  <div className="mt-4 space-y-2">
                    <div>
                      <div className="mb-1 flex justify-between text-[11px] font-medium">
                        <span>Gross Freight Savings</span>
                        <span>{formatINR(econ.grossSavings)}</span>
                      </div>
                      <div className={`h-3 w-full overflow-hidden rounded-full ${t.track}`}>
                        <div className="h-full rounded-full bg-emerald-500" style={{ width: "100%" }} />
                      </div>
                    </div>
                    <div>
                      <div className="mb-1 flex justify-between text-[11px] font-medium">
                        <span>All-In Pilot Cost</span>
                        <span>{formatINR(econ.pilotCost)}</span>
                      </div>
                      <div className={`h-3 w-full overflow-hidden rounded-full ${t.track}`}>
                        <div
                          className={`h-full rounded-full ${econ.withinTarget ? "bg-sky-500" : "bg-rose-500"}`}
                          style={{
                            width: `${Math.min(100, econ.grossSavings > 0 ? Math.max(2, (econ.pilotCost / econ.grossSavings) * 100) : 0)}%`,
                          }}
                        />
                      </div>
                    </div>
                  </div>
                </div>
              </div>
            </div>
          </div>
        )}
      </main>
    </div>
  );
}
