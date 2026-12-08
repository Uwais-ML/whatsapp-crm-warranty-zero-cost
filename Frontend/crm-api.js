function resolveApiUrl(storageKey, localDefault) {
  const isLocalHost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
  const saved = localStorage.getItem(storageKey);
  if (!isLocalHost && (!saved || /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/i.test(saved))) {
    return window.location.origin;
  }
  return saved || (isLocalHost && ["5173", "5174"].includes(window.location.port) ? localDefault : window.location.origin);
}

export function getApiConfig() {
  return {
    publicUrl: resolveApiUrl("repairPublicApiUrl", "http://localhost:8000").replace(/\/+$/, ""),
    adminUrl: resolveApiUrl("repairAdminApiUrl", "http://localhost:8001").replace(/\/+$/, ""),
    adminToken: sessionStorage.getItem("repairAdminToken") || "",
  };
}

export function escapeHtml(value = "") {
  return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[ch]);
}

export function formatInr(amount) {
  const num = Number(amount || 0);
  return `₹${Number.isFinite(num) ? num.toLocaleString("en-IN") : "0"}`;
}

export function formatPhoneDisplay(phone = "") {
  const raw = String(phone || "").trim();
  const digits = raw.replace(/\D/g, "");
  if (digits.length === 12 && digits.startsWith("91")) {
    return `+91 ${digits.slice(2, 7)} ${digits.slice(7)}`;
  }
  if (digits.length === 10) {
    return `+91 ${digits.slice(0, 5)} ${digits.slice(5)}`;
  }
  return raw || "—";
}

export function formatDateShort(value) {
  if (!value) return "—";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return String(value).slice(0, 10);
  return new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric" }).format(parsed);
}

export function formatTimeShort(value) {
  if (!value) return "";
  const parsed = new Date(value);
  if (Number.isNaN(parsed.getTime())) return "";
  return new Intl.DateTimeFormat("en-IN", { hour: "numeric", minute: "2-digit" }).format(parsed);
}

export function initialsFor(name) {
  const text = String(name || "").trim();
  if (!text || text.toLowerCase() === "unnamed customer") return "?";
  return text.split(/\s+/).slice(0, 2).map((part) => part[0] || "").join("").toUpperCase() || "?";
}

export function showToast(message, type = "success") {
  window.dispatchEvent(new CustomEvent("app:show-toast", { detail: { message, type } }));
}

async function requestJson(baseUrl, path, options = {}, token = "") {
  const headers = new Headers(options.headers || {});
  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  if (options.body && !isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (token) headers.set("Authorization", `Bearer ${token}`);

  let response;
  try {
    response = await fetch(`${baseUrl}${path}`, { ...options, headers });
  } catch {
    throw new Error(`Could not reach ${baseUrl}. Check your API URL and server status.`);
  }
  const text = await response.text();
  let parsed = null;
  if (text) {
    try { parsed = JSON.parse(text); } catch { parsed = text; }
  }
  if (!response.ok) {
    const detail = typeof parsed === "object" && parsed !== null ? (parsed.detail || parsed.message) : parsed;
    throw new Error(detail || `Request failed (${response.status}).`);
  }
  return parsed;
}

export function adminFetch(path, options = {}) {
  const { adminUrl, adminToken } = getApiConfig();
  if (!adminToken) return Promise.reject(new Error("Add the admin API token in Settings first."));
  return requestJson(adminUrl, path, options, adminToken);
}

export function publicFetch(path, options = {}) {
  const { publicUrl } = getApiConfig();
  return requestJson(publicUrl, path, options, "");
}

export async function downloadAdminCsv(path, filename = "template.csv") {
  const { adminUrl, adminToken } = getApiConfig();
  if (!adminToken) throw new Error("Add the admin API token in Settings first.");
  const response = await fetch(`${adminUrl}${path}`, {
    headers: { Authorization: `Bearer ${adminToken}` },
  });
  if (!response.ok) throw new Error(`Download failed (${response.status}).`);
  const blob = await response.blob();
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = filename;
  document.body.append(link);
  link.click();
  link.remove();
  URL.revokeObjectURL(url);
}
