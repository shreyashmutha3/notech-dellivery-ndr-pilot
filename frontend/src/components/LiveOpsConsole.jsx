import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  apiFetch,
  clearStoredSession,
  getApiBaseUrl,
  getStoredSession,
  saveStoredSession,
} from "../api";

const FILTER_OPTIONS = [
  { id: "all", label: "All" },
  { id: "needs_attention", label: "Needs Attention" },
  { id: "rescued", label: "Rescued" },
  { id: "escalated", label: "Escalated" },
  { id: "human", label: "Human Takeover" },
  { id: "opted_out", label: "Opted Out" },
  { id: "hygiene", label: "Address Hygiene" },
];

const AUTO_REFRESH_MS = 15000;

function formatTime(iso) {
  if (!iso) return "—";
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return String(iso);
    return d.toLocaleString("en-IN", {
      hour: "2-digit",
      minute: "2-digit",
      day: "2-digit",
      month: "short",
    });
  } catch {
    return String(iso);
  }
}

export function normalizeArray(value) {
  return Array.isArray(value) ? value : [];
}

export default function LiveOpsConsole({ dark }) {
  const [session, setSession] = useState(() => getStoredSession());
  const [username, setUsername] = useState("gurugram_ops");
  const [password, setPassword] = useState("");
  const [authLoading, setAuthLoading] = useState(false);
  const [authError, setAuthError] = useState("");

  const [wakingUp, setWakingUp] = useState(false);
  const [queue, setQueue] = useState([]);
  const [queueTotal, setQueueTotal] = useState(0);
  const [queueLoading, setQueueLoading] = useState(false);
  const [queueError, setQueueError] = useState("");
  const [lastSyncedAt, setLastSyncedAt] = useState(null);

  const [telemetry, setTelemetry] = useState(null);
  const [dlqItems, setDlqItems] = useState([]);
  const [dlqTotal, setDlqTotal] = useState(0);

  const [filter, setFilter] = useState("all");
  const [search, setSearch] = useState("");
  const [selectedId, setSelectedId] = useState("");
  const [rightTab, setRightTab] = useState("chat"); // chat | timeline | dlq

  const [thread, setThread] = useState(null);
  const [threadLoading, setThreadLoading] = useState(false);
  const [timeline, setTimeline] = useState([]);
  const [actionMsg, setActionMsg] = useState(null); // { type: 'ok'|'err'|'conflict', text }
  const [replyText, setReplyText] = useState("");
  const [actionBusy, setActionBusy] = useState(false);

  const [revealedPii, setRevealedPii] = useState(null);

  const apiBaseLabel = getApiBaseUrl() || "(same origin proxy)";

  const cardClass = dark
    ? "bg-slate-900 border-slate-800 text-slate-100"
    : "bg-white border-slate-200 text-slate-900";
  const subText = dark ? "text-slate-400" : "text-slate-500";
  const inputClass = dark
    ? "bg-slate-950 border-slate-700 text-slate-100 placeholder-slate-500"
    : "bg-white border-slate-300 text-slate-900 placeholder-slate-400";

  const handleUnauthorized = useCallback(() => {
    setSession(null);
    setQueue([]);
    setThread(null);
    setTimeline([]);
    setRevealedPii(null);
  }, []);

  const loadOverview = useCallback(async ({ silent = false } = {}) => {
    if (!session) return;
    if (!silent) setQueueLoading(true);
    setQueueError("");
    try {
      const [qData, tData, dData] = await Promise.all([
        apiFetch("/desk/queue?limit=200", {
          onWakingUp: silent ? null : setWakingUp,
          onUnauthorized: handleUnauthorized,
        }),
        apiFetch("/desk/telemetry", { onUnauthorized: handleUnauthorized }),
        apiFetch("/desk/dlq", { onUnauthorized: handleUnauthorized }),
      ]);
      const items = normalizeArray(qData?.items);
      setQueue(items);
      setQueueTotal(Number.isFinite(Number(qData?.total)) ? Number(qData.total) : items.length);
      setTelemetry(tData && typeof tData === "object" ? tData : null);
      const dlq = normalizeArray(dData?.items);
      setDlqItems(dlq);
      setDlqTotal(Number.isFinite(Number(dData?.total)) ? Number(dData.total) : dlq.length);
      setLastSyncedAt(new Date());
      setSelectedId((prev) =>
        prev && items.some((x) => x && x.ndr_id === prev) ? prev : items[0]?.ndr_id || "",
      );
    } catch (err) {
      if (err?.status !== 401) {
        setQueueError(err?.message || "Failed to load queue from backend.");
      }
    } finally {
      if (!silent) setQueueLoading(false);
    }
  }, [session, handleUnauthorized]);

  const loadSelectedDetails = useCallback(async (ndrId) => {
    if (!session || !ndrId) {
      setThread(null);
      setTimeline([]);
      return;
    }
    setThreadLoading(true);
    setRevealedPii(null);
    try {
      const [trData, tlData] = await Promise.all([
        apiFetch(`/desk/${encodeURIComponent(ndrId)}/transcript`, {
          onUnauthorized: handleUnauthorized,
        }),
        apiFetch(`/desk/${encodeURIComponent(ndrId)}/timeline`, {
          onUnauthorized: handleUnauthorized,
        }),
      ]);
      setThread(trData && typeof trData === "object" ? trData : null);
      setTimeline(normalizeArray(tlData?.timeline));
    } catch (err) {
      if (err?.status !== 401) {
        setActionMsg({ type: "err", text: err?.message || "Failed to load conversation." });
      }
    } finally {
      setThreadLoading(false);
    }
  }, [session, handleUnauthorized]);

  useEffect(() => {
    if (!session) return;
    loadOverview();
    const id = setInterval(() => {
      if (document.visibilityState === "visible") {
        // Reads ONLY from backend database/memory — zero TMS API calls
        loadOverview({ silent: true });
      }
    }, AUTO_REFRESH_MS);
    return () => clearInterval(id);
  }, [session, loadOverview]);

  useEffect(() => {
    if (session && selectedId) {
      loadSelectedDetails(selectedId);
    }
  }, [session, selectedId, loadSelectedDetails]);

  const handleLogin = async (e) => {
    e.preventDefault();
    setAuthError("");
    setAuthLoading(true);
    try {
      const data = await apiFetch("/auth/login", {
        method: "POST",
        body: { username, password },
        onWakingUp: setWakingUp,
      });
      saveStoredSession(data.token, data.username);
      setPassword("");
      setSession({ token: data.token, username: data.username });
    } catch (err) {
      setAuthError(err?.message || "Login failed.");
    } finally {
      setAuthLoading(false);
    }
  };

  const handleLogout = async () => {
    try {
      await apiFetch("/auth/logout", { method: "POST" });
    } catch {
      // ignore logout network errors
    }
    clearStoredSession();
    handleUnauthorized();
  };

  const handleTakeoverOrRelease = async (mode) => {
    if (!thread) return;
    setActionBusy(true);
    setActionMsg(null);
    try {
      const path = `/desk/${encodeURIComponent(thread.ndr_id)}/${mode}`;
      const res = await apiFetch(path, {
        method: "POST",
        headers: { "X-Lock-Version": String(thread.lock_version) },
        body: { agent_id: session.username, lock_version: thread.lock_version },
        onUnauthorized: handleUnauthorized,
      });
      setActionMsg({
        type: "ok",
        text:
          mode === "takeover"
            ? `Thread taken over (lock v${res.lock_version}). Automated bot replies paused.`
            : `Thread released back to automated assistant (lock v${res.lock_version}).`,
      });
      await Promise.all([loadOverview({ silent: true }), loadSelectedDetails(thread.ndr_id)]);
    } catch (err) {
      if (err?.status === 409) {
        setActionMsg({
          type: "conflict",
          text: `409 Lock Conflict: another agent updated this shipment. Click Refresh Queue and retry. (${err.message})`,
        });
      } else {
        setActionMsg({ type: "err", text: err?.message || `Could not ${mode} thread.` });
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleHumanReply = async (e) => {
    e.preventDefault();
    if (!thread || !replyText.trim()) return;
    setActionBusy(true);
    setActionMsg(null);
    try {
      await apiFetch(`/desk/${encodeURIComponent(thread.ndr_id)}/reply`, {
        method: "POST",
        body: { agent_id: session.username, message: replyText.trim() },
        onUnauthorized: handleUnauthorized,
      });
      setReplyText("");
      setActionMsg({ type: "ok", text: "Manual reply saved and audited." });
      await loadSelectedDetails(thread.ndr_id);
    } catch (err) {
      setActionMsg({ type: "err", text: err?.message || "Failed to send manual reply." });
    } finally {
      setActionBusy(false);
    }
  };

  const handleRevealPii = async () => {
    if (!thread) return;
    setActionBusy(true);
    setActionMsg(null);
    try {
      const res = await apiFetch(`/desk/${encodeURIComponent(thread.ndr_id)}/pii-reveal`, {
        method: "POST",
        body: { agent_id: session.username, reason: "Ops verification from Gurugram console" },
        onUnauthorized: handleUnauthorized,
      });
      setRevealedPii(res);
      await loadSelectedDetails(thread.ndr_id);
    } catch (err) {
      setActionMsg({ type: "err", text: err?.message || "Could not reveal PII." });
    } finally {
      setActionBusy(false);
    }
  };

  const filteredQueue = useMemo(() => {
    const q = search.trim().toLowerCase();
    return queue.filter((item) => {
      if (!item || typeof item !== "object") return false;
      if (filter === "needs_attention" && !["OUTBOUND_SENT", "REMINDER_SENT", "AWAITING_CONFIRMATION", "INGESTED"].includes(item.state)) return false;
      if (filter === "rescued" && item.state !== "RESOLVED") return false;
      if (filter === "escalated" && !["ESCALATED_DESK", "CLOSED_POLITELY"].includes(item.state)) return false;
      if (filter === "human" && item.owner_type !== "HUMAN") return false;
      if (filter === "opted_out" && !item.opted_out) return false;
      if (filter === "hygiene" && !item.needs_address_hygiene) return false;
      if (!q) return true;
      return [item.ndr_id, item.awb, item.brand, item.city, item.reason_code]
        .some((v) => String(v || "").toLowerCase().includes(q));
    });
  }, [queue, filter, search]);

  const summary = telemetry?.summary && typeof telemetry.summary === "object" ? telemetry.summary : null;

  if (!session) {
    return (
      <div className="max-w-md mx-auto py-10">
        <div className={`border rounded-2xl p-6 shadow-sm ${cardClass}`}>
          <h2 className="text-lg font-semibold mb-1">Gurugram NDR Desk Login</h2>
          <p className={`text-xs mb-5 ${subText}`}>
            Protected ops console connected to <span className="font-mono">{apiBaseLabel}</span>.
          </p>
          {wakingUp && (
            <div className="mb-4 rounded-xl border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-800">
              Server is waking up (Render free tier can take up to ~50 seconds). Hang tight…
            </div>
          )}
          {authError && (
            <div className="mb-4 rounded-xl border border-rose-300 bg-rose-50 px-3 py-2 text-xs text-rose-800">
              {authError}
            </div>
          )}
          <form onSubmit={handleLogin} className="space-y-3">
            <div>
              <label className="block text-xs font-medium mb-1">Username</label>
              <input
                type="text"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                required
                className={`w-full rounded-lg border px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-sky-500 ${inputClass}`}
              />
            </div>
            <div>
              <label className="block text-xs font-medium mb-1">Password</label>
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                required
                autoComplete="current-password"
                className={`w-full rounded-lg border px-3 py-2 text-sm outline-none focus:ring-2 focus:ring-sky-500 ${inputClass}`}
              />
            </div>
            <button
              type="submit"
              disabled={authLoading}
              className="w-full rounded-lg bg-sky-600 hover:bg-sky-700 disabled:opacity-60 text-white text-sm font-medium py-2 transition"
            >
              {authLoading ? "Signing in…" : "Sign In to Live Desk"}
            </button>
          </form>
        </div>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      {/* Header Bar */}
      <div className={`border rounded-xl px-4 py-3 flex flex-wrap items-center justify-between gap-3 ${cardClass}`}>
        <div className="text-xs space-y-0.5">
          <div className="font-semibold flex items-center gap-2">
            <span className="inline-block w-2 h-2 rounded-full bg-emerald-500" />
            Live API Connected — {session.username}
          </div>
          <div className={subText}>
            Backend: <span className="font-mono">{apiBaseLabel}</span> · Auto-refresh every 15s (zero TMS calls)
            {lastSyncedAt ? ` · Synced ${lastSyncedAt.toLocaleTimeString()}` : ""}
          </div>
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={() => loadOverview()}
            disabled={queueLoading}
            className="text-xs font-medium px-3 py-1.5 rounded-lg border border-sky-500 text-sky-600 hover:bg-sky-500/10"
          >
            {queueLoading ? "Refreshing…" : "Refresh Queue"}
          </button>
          <button
            onClick={handleLogout}
            className={`text-xs font-medium px-3 py-1.5 rounded-lg border ${dark ? "border-slate-700 text-slate-300" : "border-slate-300 text-slate-600"}`}
          >
            Sign Out
          </button>
        </div>
      </div>

      {wakingUp && (
        <div className="rounded-xl border border-amber-300 bg-amber-50 px-4 py-2.5 text-xs text-amber-800">
          Server is waking up (Render free tier can take up to ~50 seconds). Please wait…
        </div>
      )}
      {queueError && (
        <div className="rounded-xl border border-rose-300 bg-rose-50 px-4 py-2.5 text-xs text-rose-800 flex items-center justify-between">
          <span>{queueError}</span>
          <button onClick={() => loadOverview()} className="underline font-medium">Retry</button>
        </div>
      )}

      {/* Real Telemetry Strip */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
        {[
          { label: "Total NDRs Loaded", value: queueTotal, note: "Live DB" },
          { label: "Rescued", value: summary?.rescued_count ?? "—", note: "Live telemetry" },
          {
            label: "Cost / Rescued (Est.)",
            value: summary?.cost_per_rescued_inr != null ? `₹${summary.cost_per_rescued_inr}` : "—",
            note: "Target ≤ ₹10 (estimate)",
          },
          { label: "PII Leaks", value: summary?.pii_leak_count ?? 0, note: "Zero-PII telemetry" },
          { label: "DLQ Quarantined", value: dlqTotal, note: telemetry?.circuit_breaker ? `Breaker: ${telemetry.circuit_breaker}` : "" },
        ].map((kpi) => (
          <div key={kpi.label} className={`border rounded-xl p-3 ${cardClass}`}>
            <div className={`text-[11px] font-medium ${subText}`}>{kpi.label}</div>
            <div className="text-xl font-bold mt-0.5">{kpi.value}</div>
            <div className={`text-[10px] mt-0.5 ${subText}`}>{kpi.note}</div>
          </div>
        ))}
      </div>

      {/* Main Split Console */}
      <div className="grid grid-cols-1 lg:grid-cols-12 gap-4">
        {/* Left Pane: Queue */}
        <div className={`lg:col-span-5 border rounded-2xl overflow-hidden flex flex-col max-h-[680px] ${cardClass}`}>
          <div className={`p-3 border-b space-y-2 ${dark ? "border-slate-800" : "border-slate-200"}`}>
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Search NDR ID, AWB, brand, city…"
              className={`w-full rounded-lg border px-3 py-1.5 text-xs outline-none ${inputClass}`}
            />
            <div className="flex flex-wrap gap-1">
              {FILTER_OPTIONS.map((f) => (
                <button
                  key={f.id}
                  onClick={() => setFilter(f.id)}
                  className={`text-[11px] px-2.5 py-1 rounded-full font-medium transition ${
                    filter === f.id
                      ? "bg-sky-600 text-white"
                      : dark
                        ? "bg-slate-800 text-slate-300 hover:bg-slate-700"
                        : "bg-slate-100 text-slate-600 hover:bg-slate-200"
                  }`}
                >
                  {f.label}
                </button>
              ))}
            </div>
          </div>

          <div className="overflow-y-auto divide-y flex-1">
            {queueLoading && queue.length === 0 ? (
              <div className={`p-6 text-xs text-center ${subText}`}>Loading live queue…</div>
            ) : filteredQueue.length === 0 ? (
              <div className={`p-6 text-xs text-center ${subText}`}>No shipments match this filter.</div>
            ) : (
              filteredQueue.map((item) => {
                const active = item.ndr_id === selectedId;
                return (
                  <button
                    key={item.ndr_id}
                    onClick={() => {
                      setSelectedId(item.ndr_id);
                      setActionMsg(null);
                    }}
                    className={`w-full text-left p-3 transition border-b ${
                      dark ? "border-slate-800" : "border-slate-100"
                    } ${active ? (dark ? "bg-sky-950/60" : "bg-sky-50") : dark ? "hover:bg-slate-800/50" : "hover:bg-slate-50"}`}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-xs font-semibold font-mono">{item.ndr_id}</span>
                      <span className={`text-[10px] px-1.5 py-0.5 rounded font-medium ${
                        item.opted_out
                          ? "bg-rose-100 text-rose-700"
                          : item.owner_type === "HUMAN"
                            ? "bg-amber-100 text-amber-800"
                            : item.state === "RESOLVED"
                              ? "bg-emerald-100 text-emerald-700"
                              : "bg-slate-100 text-slate-700"
                      }`}>
                        {item.opted_out ? "OPT-OUT" : item.owner_type === "HUMAN" ? "HUMAN" : item.state}
                      </span>
                    </div>
                    <div className={`text-[11px] mt-1 flex items-center justify-between ${subText}`}>
                      <span>{item.brand} · {item.city} · ₹{item.cod_amount_inr}</span>
                      <span>v{item.lock_version}</span>
                    </div>
                    <div className="flex flex-wrap gap-1 mt-1.5">
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-sky-500/10 text-sky-600">{item.reason_code}</span>
                      <span className="text-[10px] px-1.5 py-0.5 rounded bg-indigo-500/10 text-indigo-600">{item.effective_language}</span>
                      {item.needs_address_hygiene && (
                        <span className="text-[10px] px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700">Hygiene</span>
                      )}
                      {item.sla_status && (
                        <span className={`text-[10px] px-1.5 py-0.5 rounded ${
                          item.sla_status === "BREACHED" ? "bg-rose-500/15 text-rose-700" : "bg-emerald-500/10 text-emerald-700"
                        }`}>
                          SLA: {item.sla_status}
                        </span>
                      )}
                    </div>
                  </button>
                );
              })
            )}
          </div>
        </div>

        {/* Right Pane: Chat / Timeline / DLQ */}
        <div className={`lg:col-span-7 border rounded-2xl overflow-hidden flex flex-col max-h-[680px] ${cardClass}`}>
          <div className={`px-4 py-3 border-b flex flex-wrap items-center justify-between gap-2 ${dark ? "border-slate-800" : "border-slate-200"}`}>
            <div className="flex items-center gap-1.5">
              {[
                { id: "chat", label: "Conversation" },
                { id: "timeline", label: `Timeline (${timeline.length})` },
                { id: "dlq", label: `DLQ (${dlqTotal})` },
              ].map((t) => (
                <button
                  key={t.id}
                  onClick={() => setRightTab(t.id)}
                  className={`text-xs px-3 py-1.5 rounded-lg font-medium ${
                    rightTab === t.id
                      ? "bg-sky-600 text-white"
                      : dark ? "text-slate-300 hover:bg-slate-800" : "text-slate-600 hover:bg-slate-100"
                  }`}
                >
                  {t.label}
                </button>
              ))}
            </div>
            {thread && (
              <div className="flex items-center gap-2">
                {thread.owner_type === "HUMAN" ? (
                  <button
                    disabled={actionBusy || thread.opted_out}
                    onClick={() => handleTakeoverOrRelease("release")}
                    className="text-xs px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-700 disabled:opacity-50 text-white font-medium"
                  >
                    Release to AI (v{thread.lock_version})
                  </button>
                ) : (
                  <button
                    disabled={actionBusy}
                    onClick={() => handleTakeoverOrRelease("takeover")}
                    className="text-xs px-3 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-700 disabled:opacity-50 text-white font-medium"
                  >
                    Take Over (v{thread.lock_version})
                  </button>
                )}
                <button
                  disabled={actionBusy}
                  onClick={handleRevealPii}
                  className={`text-xs px-2.5 py-1.5 rounded-lg border ${dark ? "border-slate-700 text-slate-300" : "border-slate-300 text-slate-700"}`}
                >
                  Reveal PII (Audited)
                </button>
              </div>
            )}
          </div>

          {actionMsg && (
            <div className={`mx-4 mt-3 rounded-lg border px-3 py-2 text-xs flex items-center justify-between ${
              actionMsg.type === "ok"
                ? "border-emerald-300 bg-emerald-50 text-emerald-800"
                : "border-rose-300 bg-rose-50 text-rose-800"
            }`}>
              <span>{actionMsg.text}</span>
              {actionMsg.type === "conflict" && (
                <button onClick={() => loadOverview()} className="underline font-semibold ml-2">Refresh</button>
              )}
            </div>
          )}

          {revealedPii && (
            <div className="mx-4 mt-3 rounded-lg border border-amber-300 bg-amber-50 px-3 py-2 text-xs text-amber-900">
              <div className="font-semibold">Audited PII Reveal (seq #{revealedPii.audit_seq ?? "—"})</div>
              <div>Phone: {revealedPii.phone || "—"} · Address: {revealedPii.address?.line1 || "—"}, {revealedPii.address?.pincode || "—"}</div>
            </div>
          )}

          <div className="p-4 overflow-y-auto flex-1">
            {rightTab === "dlq" ? (
              dlqItems.length === 0 ? (
                <div className={`text-xs text-center py-10 ${subText}`}>DLQ is empty — zero malformed records quarantined.</div>
              ) : (
                <div className="space-y-2">
                  {dlqItems.map((d, idx) => (
                    <div key={d?.dlq_id || idx} className={`border rounded-lg p-3 text-xs ${dark ? "border-slate-800 bg-slate-950" : "border-slate-200 bg-slate-50"}`}>
                      <div className="font-semibold">Line {d?.line_no ?? "—"} · {d?.error || "UNKNOWN"}</div>
                      <div className={subText}>{d?.detail || "—"}</div>
                      <div className="font-mono text-[10px] mt-1 break-all">sha256: {d?.payload_sha256 || "—"}</div>
                    </div>
                  ))}
                </div>
              )
            ) : !selectedId || (!thread && !threadLoading) ? (
              <div className={`text-xs text-center py-10 ${subText}`}>Select a shipment from the queue to inspect it.</div>
            ) : threadLoading ? (
              <div className={`text-xs text-center py-10 ${subText}`}>Loading shipment details…</div>
            ) : rightTab === "timeline" ? (
              timeline.length === 0 ? (
                <div className={`text-xs text-center py-10 ${subText}`}>No audit events recorded yet.</div>
              ) : (
                <div className="space-y-2">
                  {timeline.map((ev, idx) => (
                    <div key={ev?.seq ?? idx} className={`border rounded-lg p-3 text-xs ${dark ? "border-slate-800 bg-slate-950" : "border-slate-200 bg-slate-50"}`}>
                      <div className="flex items-center justify-between font-semibold">
                        <span>#{ev?.seq ?? idx + 1} · {ev?.event_type || "EVENT"}</span>
                        <span className={subText}>{formatTime(ev?.ts_utc)}</span>
                      </div>
                      <div className={`text-[11px] mt-1 ${subText}`}>
                        actor: {ev?.actor || "unknown"}
                        {ev?.lock_version != null ? ` · lock v${ev.lock_version}` : ""}
                        {ev?.status_code != null ? ` · HTTP ${ev.status_code}` : ""}
                        {ev?.idempotency_key ? ` · key: ${ev.idempotency_key}` : ""}
                      </div>
                    </div>
                  ))}
                </div>
              )
            ) : (
              <div className="space-y-3">
                {normalizeArray(thread?.transcript).length === 0 ? (
                  <div className={`text-xs text-center py-8 ${subText}`}>No messages yet for {thread?.ndr_id || selectedId}.</div>
                ) : (
                  normalizeArray(thread?.transcript).map((m, idx) => (
                    <div
                      key={`${m?.ts_utc || idx}-${idx}`}
                      className={`max-w-[85%] rounded-xl px-3.5 py-2.5 text-xs ${
                        m?.role === "customer"
                          ? dark ? "bg-slate-800 text-slate-100" : "bg-slate-100 text-slate-900"
                          : m?.role === "agent"
                            ? "ml-auto bg-amber-600 text-white"
                            : m?.role === "system"
                              ? "mx-auto text-center bg-rose-500/10 text-rose-600 border border-rose-500/20"
                              : "ml-auto bg-sky-600 text-white"
                      }`}
                    >
                      <div className="text-[10px] opacity-80 mb-0.5 uppercase tracking-wide">
                        {m?.role === "agent" ? `Agent (${m?.agent_id || "ops"})` : m?.role || "message"} · {formatTime(m?.ts_utc)}
                      </div>
                      <div>{String(m?.text ?? "")}</div>
                    </div>
                  ))
                )}
              </div>
            )}
          </div>

          {rightTab === "chat" && thread && (
            <form onSubmit={handleHumanReply} className={`p-3 border-t flex gap-2 ${dark ? "border-slate-800" : "border-slate-200"}`}>
              <input
                type="text"
                value={replyText}
                onChange={(e) => setReplyText(e.target.value)}
                disabled={thread.owner_type !== "HUMAN" || thread.opted_out || actionBusy}
                placeholder={
                  thread.opted_out
                    ? "Customer opted out — messaging blocked"
                    : thread.owner_type !== "HUMAN"
                      ? "Click 'Take Over' first to send a manual reply…"
                      : "Type manual ops reply…"
                }
                className={`flex-1 rounded-lg border px-3 py-2 text-xs outline-none disabled:opacity-60 ${inputClass}`}
              />
              <button
                type="submit"
                disabled={thread.owner_type !== "HUMAN" || thread.opted_out || !replyText.trim() || actionBusy}
                className="px-4 py-2 rounded-lg bg-sky-600 hover:bg-sky-700 disabled:opacity-50 text-white text-xs font-medium"
              >
                Send
              </button>
            </form>
          )}
        </div>
      </div>
    </div>
  );
}
