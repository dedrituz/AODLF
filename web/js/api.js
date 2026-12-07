const TOKEN_STORAGE_KEY = "aodlf_access_token";
const SUSPENDED_STORAGE_KEY = "aodlf_suspended";

let onSuspendedHandler = null;
let onUnauthorizedHandler = null;

export function setAuthErrorHandlers({ onSuspended, onUnauthorized }) {
  onSuspendedHandler = onSuspended;
  onUnauthorizedHandler = onUnauthorized;
}

export function getToken() {
  return localStorage.getItem(TOKEN_STORAGE_KEY);
}

export function setToken(token) {
  if (token) {
    localStorage.setItem(TOKEN_STORAGE_KEY, token);
  } else {
    localStorage.removeItem(TOKEN_STORAGE_KEY);
  }
}

export function saveSuspendedDetail(detailObj) {
  sessionStorage.setItem(SUSPENDED_STORAGE_KEY, JSON.stringify(detailObj || {}));
}

export function clearSuspendedDetail() {
  sessionStorage.removeItem(SUSPENDED_STORAGE_KEY);
}

export function readSuspendedDetail() {
  try {
    const raw = sessionStorage.getItem(SUSPENDED_STORAGE_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function extractErrorMessage(payload, fallback = "Request failed") {
  if (!payload) return fallback;
  if (typeof payload === "string") return payload;
  if (typeof payload.detail === "string") return payload.detail;
  if (payload.detail && typeof payload.detail === "object") {
    return payload.detail.detail || payload.detail.message || fallback;
  }
  return payload.message || fallback;
}

function handleAuthFailure(status, data, skipAuth) {
  const detailObj = data && typeof data.detail === "object" ? data.detail : null;
  if (status === 403 && detailObj && detailObj.code === "ACCOUNT_SUSPENDED") {
    setToken(null);
    saveSuspendedDetail(detailObj);
    if (onSuspendedHandler) {
      onSuspendedHandler(detailObj);
    } else if (window.location.pathname !== "/suspended") {
      window.location.href = "/suspended";
    }
    return;
  }
  if (status === 403 && detailObj && detailObj.code === "ACCOUNT_PENDING") {
    if (window.location.pathname !== "/me") {
      window.location.href = "/me";
    }
    return;
  }
  if (status === 401 && !skipAuth) {
    setToken(null);
    if (onUnauthorizedHandler) {
      onUnauthorizedHandler(extractErrorMessage(data, "Session expired."));
    } else if (window.location.pathname !== "/login") {
      window.location.href = "/login";
    }
  }
}

export async function apiFetch(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (options.body && !(options.body instanceof FormData) && !headers["Content-Type"]) {
    headers["Content-Type"] = "application/json";
  }

  const token = getToken();
  if (token && !options.skipAuth) {
    headers["Authorization"] = `Bearer ${token}`;
  }

  const res = await fetch(path, { ...options, headers });
  const text = await res.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }

  if (!res.ok) {
    handleAuthFailure(res.status, data, options.skipAuth);
    const err = new Error(extractErrorMessage(data, `HTTP ${res.status}`));
    err.status = res.status;
    err.payload = data;
    throw err;
  }
  return data;
}

export async function streamChatSSE(chatId, body, onEvent, { signal } = {}) {
  const token = getToken();
  const res = await fetch(`/api/chats/${encodeURIComponent(chatId)}/stream`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: JSON.stringify(body),
    signal,
  });

  if (!res.ok) {
    const text = await res.text();
    let data = null;
    try { data = JSON.parse(text); } catch { data = { detail: text }; }
    handleAuthFailure(res.status, data, false);
    const err = new Error(extractErrorMessage(data, `HTTP ${res.status}`));
    err.status = res.status;
    err.payload = data;
    throw err;
  }

  const reader = res.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  const processBlock = (block) => {
    const lines = block.split(/\r?\n/);
    let eventName = "message";
    const dataLines = [];
    for (const line of lines) {
      if (line.startsWith("event:")) {
        eventName = line.slice(6).trim();
      } else if (line.startsWith("data:")) {
        dataLines.push(line.slice(5).trimStart());
      }
    }
    if (dataLines.length === 0) return;
    const rawData = dataLines.join("\n");
    let parsed = { content: rawData, metadata: {} };
    try {
      parsed = JSON.parse(rawData);
    } catch {
      // keep raw
    }
    onEvent(eventName, parsed);
  };

  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx;
      while ((idx = buffer.search(/\r?\n\r?\n/)) !== -1) {
        const block = buffer.slice(0, idx);
        const sepMatch = buffer.slice(idx).match(/^\r?\n\r?\n/);
        buffer = buffer.slice(idx + (sepMatch ? sepMatch[0].length : 2));
        if (block.trim()) processBlock(block);
      }
    }
    if (buffer.trim()) processBlock(buffer);
  } catch (err) {
    try {
      await reader.cancel();
    } catch {
      // ignore cancel errors
    }
    throw err;
  }
}
