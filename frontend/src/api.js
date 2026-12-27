// API client reading base URL strictly from VITE_API_BASE_URL (no hardcoded backend URLs).
// Ops session tokens live in sessionStorage only — passwords are never stored in frontend code.

const TOKEN_KEY = "dellivery_ops_session_token";
const USER_KEY = "dellivery_ops_session_user";

export function getApiBaseUrl() {
  const raw = (import.meta.env.VITE_API_BASE_URL || "").trim();
  return raw.replace(/\/+$/, "");
}

export function getStoredSession() {
  try {
    const token = sessionStorage.getItem(TOKEN_KEY) || "";
    const username = sessionStorage.getItem(USER_KEY) || "";
    return token ? { token, username } : null;
  } catch {
    return null;
  }
}

export function saveStoredSession(token, username) {
  try {
    sessionStorage.setItem(TOKEN_KEY, token);
    sessionStorage.setItem(USER_KEY, username);
  } catch {
    // ignore storage quota errors
  }
}

export function clearStoredSession() {
  try {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(USER_KEY);
  } catch {
    // ignore
  }
}

export class ApiError extends Error {
  constructor(message, { status = 0, data = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.data = data;
  }
}

export async function apiFetch(
  path,
  { method = "GET", body = undefined, headers = {}, onWakingUp = null, onUnauthorized = null, timeoutMs = 65000 } = {},
) {
  const baseUrl = getApiBaseUrl();
  const url = `${baseUrl}${path.startsWith("/") ? path : `/${path}`}`;
  const session = getStoredSession();

  const reqHeaders = {
    ...(body !== undefined ? { "Content-Type": "application/json" } : {}),
    ...(session?.token ? { Authorization: `Bearer ${session.token}` } : {}),
    ...headers,
  };

  const controller = new AbortController();
  const timeoutId = setTimeout(() => controller.abort(), timeoutMs);
  const wakeTimer =
    typeof onWakingUp === "function"
      ? setTimeout(() => onWakingUp(true), 4000)
      : null;

  try {
    const resp = await fetch(url, {
      method,
      headers: reqHeaders,
      body: body !== undefined ? JSON.stringify(body) : undefined,
      signal: controller.signal,
    });

    if (wakeTimer) clearTimeout(wakeTimer);
    if (typeof onWakingUp === "function") onWakingUp(false);

    let data = null;
    const text = await resp.text();
    if (text) {
      try {
        data = JSON.parse(text);
      } catch {
        data = { detail: text };
      }
    }

    if (resp.status === 401 && path !== "/auth/login") {
      clearStoredSession();
      if (typeof onUnauthorized === "function") onUnauthorized();
    }

    if (!resp.ok) {
      const msg = (data && (data.detail || data.message || data.error)) || `Request failed (HTTP ${resp.status})`;
      throw new ApiError(String(msg), { status: resp.status, data });
    }
    return data;
  } catch (err) {
    if (wakeTimer) clearTimeout(wakeTimer);
    if (typeof onWakingUp === "function") onWakingUp(false);
    if (err instanceof ApiError) throw err;
    if (err?.name === "AbortError") {
      throw new ApiError("Server took too long to respond (may still be waking up). Please retry.", { status: 0 });
    }
    throw new ApiError("Could not reach the backend API. Check VITE_API_BASE_URL and CORS settings.", { status: 0 });
  } finally {
    clearTimeout(timeoutId);
  }
}
