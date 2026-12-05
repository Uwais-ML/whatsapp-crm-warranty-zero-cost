const DAYS = [
  ["monday", "Mon"],
  ["tuesday", "Tue"],
  ["wednesday", "Wed"],
  ["thursday", "Thu"],
  ["friday", "Fri"],
  ["saturday", "Sat"],
  ["sunday", "Sun"],
];

const state = {
  page: "overview",
  publicUrl: localStorage.getItem("repairPublicApiUrl") || "http://localhost:8000",
  adminUrl: localStorage.getItem("repairAdminApiUrl") || "http://localhost:8001",
  adminToken: sessionStorage.getItem("repairAdminToken") || "",
  offers: [],
  today: null,
  schedule: null,
  clients: [],
  customerProfile: null,
  selectedClient: null,
  clientFilter: "all",
  offerEditingId: "",
  simulatorBusy: false,
  conversationId: sessionStorage.getItem("repairConversationId") || crypto.randomUUID(),
  pendingChatMessages: [],
  chatDebounceTimer: null,
  chatMaxWaitTimer: null,
};
sessionStorage.setItem("repairConversationId", state.conversationId);

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

function formatTime(value) {
  if (!value) return "";
  const [hours, minutes] = String(value).split(":").map(Number);
  if (Number.isNaN(hours) || Number.isNaN(minutes)) return String(value);
  const suffix = hours >= 12 ? "PM" : "AM";
  return `${hours % 12 || 12}:${String(minutes).padStart(2, "0")} ${suffix}`;
}

function todayKey() {
  return new Intl.DateTimeFormat("en", { weekday: "long" }).format(new Date()).toLowerCase();
}

function currentDateInputValue() {
  const now = new Date();
  const localDate = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  return localDate.toISOString().slice(0, 10);
}

function setToast(message, type = "success") {
  const toast = document.createElement("div");
  toast.className = `toast${type === "error" ? " error" : ""}`;
  toast.textContent = message;
  $("#toastRegion").append(toast);
  window.setTimeout(() => toast.remove(), 4200);
}

function setPage(page) {
  const target = $(`[data-view="${page}"]`);
  if (!target) return;
  state.page = page;
  $$(".page").forEach((section) => section.classList.toggle("active", section.dataset.view === page));
  $$(".nav-item").forEach((button) => button.classList.toggle("active", button.dataset.page === page));
  $("#pageCrumb").textContent = ({
    overview: "Overview",
    business: "Business manager",
    appointments: "Appointments",
    crm: "Customer CRM",
    "owner-chat": "Owner chat",
    simulator: "Bot simulator",
    broadcasts: "Broadcasts",
  })[page] || "Overview";
  if (page === "crm") refreshCustomerData();
  window.scrollTo({ top: 0, behavior: "smooth" });
}

function updateApiPill(status, label, detail = "") {
  const pill = $("#apiPill");
  const dot = $(".status-dot", pill);
  dot.className = `status-dot ${status}`;
  $("span:last-child", pill).textContent = label;

  $("#sidebarStatusDot").className = `status-dot ${status}`;
  $("#sidebarStatusText").textContent = status === "online" ? "Public API connected" : status === "offline" ? "API unavailable" : "Checking API";
  $("#sidebarStatusDetail").textContent = detail || (status === "online" ? "Live business data is reachable" : "Check your API URLs and server status");
}

function endpointUrl(base, path) {
  return `${base.replace(/\/+$/, "")}${path}`;
}

async function apiRequest(base, path, options = {}, admin = false) {
  const headers = new Headers(options.headers || {});
  if (options.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");
  if (admin) {
    if (!state.adminToken) throw new Error("Add the admin API token in Settings before saving changes.");
    headers.set("Authorization", `Bearer ${state.adminToken}`);
  }

  let response;
  try {
    response = await fetch(endpointUrl(base, path), { ...options, headers });
  } catch (error) {
    throw new Error(`Could not reach ${base}. Check the API URL, server, and CORS settings.`);
  }

  const responseText = await response.text();
  let result = null;
  if (responseText) {
    try {
      result = JSON.parse(responseText);
    } catch {
      result = responseText;
    }
  }
  if (!response.ok) {
    const detail = typeof result === "object" && result !== null ? result.detail : result;
    const error = new Error(detail || `Request failed with status ${response.status}.`);
    error.status = response.status;
    throw error;
  }
  return result;
}

function isApiReachable(result) {
  return result.status === "fulfilled" || (Number.isInteger(result.reason?.status) && result.reason.status < 500);
}

async function refreshBusinessData(showMessage = false) {
  loadAdminAppointments();
  refreshCustomerData();
  updateApiPill("checking", "Checking connection");
  const [offersResult, todayResult, hoursResult] = await Promise.allSettled([
    apiRequest(state.publicUrl, "/offers"),
    apiRequest(state.publicUrl, "/today"),
    apiRequest(state.publicUrl, "/working-hours"),
  ]);

  state.offers = offersResult.status === "fulfilled" && Array.isArray(offersResult.value) ? offersResult.value : [];
  state.today = todayResult.status === "fulfilled" ? todayResult.value : null;
  state.schedule = hoursResult.status === "fulfilled" ? hoursResult.value?.schedule || null : null;

  const online = [offersResult, todayResult, hoursResult].some(isApiReachable);
  updateApiPill(
    online ? "online" : "offline",
    online ? "Public API connected" : "API unavailable",
    online ? "Live business data is reachable" : "Check your API URL and start the public API",
  );
  $("#publicConnectionLabel").textContent = online ? "Reachable" : "Unavailable";
  $("#adminConnectionLabel").textContent = state.adminToken ? "Token configured" : "Token required";

  renderBusinessData();
  if (showMessage) {
    if (online) setToast("Business data refreshed.");
    else setToast("Could not reach the public API. Check Settings and confirm the server is running.", "error");
  }
}

function scheduleForToday() {
  return state.schedule?.[todayKey()] || null;
}

function todayHours() {
  if (state.today?.opening_time && state.today?.closing_time) {
    return {
      closed: false,
      opening_time: state.today.opening_time,
      closing_time: state.today.closing_time,
      label: `${formatTime(state.today.opening_time)} – ${formatTime(state.today.closing_time)}`,
      source: "Today’s special hours",
    };
  }
  if (state.today?.opening_time === null && state.today?.closing_time === null && state.today?.details?.closed) {
    return { closed: true, label: "Closed today", source: "Today’s special hours" };
  }
  const schedule = scheduleForToday();
  if (schedule?.closed) return { closed: true, label: "Closed today", source: "Weekly schedule" };
  if (schedule?.opening_time && schedule?.closing_time) {
    return {
      closed: false,
      opening_time: schedule.opening_time,
      closing_time: schedule.closing_time,
      label: `${formatTime(schedule.opening_time)} – ${formatTime(schedule.closing_time)}`,
      source: "Weekly schedule",
    };
  }
  return { closed: false, label: "Not set", source: "Configure shop hours" };
}

function renderBusinessData() {
  const hour = new Date().getHours();
  const greeting = hour < 12 ? "Good morning" : hour < 17 ? "Good afternoon" : "Good evening";
  $("#greeting").innerHTML = `${greeting}, Pranav <span class="wave">✦</span>`;
  $("#dayLabel").textContent = `${new Intl.DateTimeFormat("en", { weekday: "long", month: "short", day: "numeric" }).format(new Date()).toUpperCase()} · SERVICE DESK`;

  const today = todayHours();
  $("#statOffers").textContent = String(state.offers.length);
  $("#statOffersFoot").textContent = state.offers.length ? "Visible to the customer bot" : "No active offers";
  $("#statToday").textContent = today.label;
  $("#statTodayFoot").textContent = today.source;

  const openDays = DAYS.filter(([key]) => state.schedule?.[key] && !state.schedule[key].closed).length;
  $("#statOpenDays").textContent = state.schedule ? `${openDays} / 7` : "—";
  $("#statBot").textContent = state.offers.length || state.schedule || state.today ? "Data connected" : "Ready to connect";
  $("#navOfferCount").textContent = String(state.offers.length);
  $("#businessOfferCount").textContent = String(state.offers.length);

  const notes = state.today?.details?.notes || "";
  const date = state.today?.business_date || currentDateInputValue();
  if ($("#businessDate")) $("#businessDate").value = String(date).slice(0, 10);
  if ($("#todayOpen")) $("#todayOpen").value = String(state.today?.opening_time || "").slice(0, 5);
  if ($("#todayClose")) $("#todayClose").value = String(state.today?.closing_time || "").slice(0, 5);
  if ($("#todayClosed")) {
    const closedToday = Boolean(state.today?.details?.closed);
    $("#todayClosed").checked = closedToday;
    $("#todayOpen").disabled = closedToday;
    $("#todayClose").disabled = closedToday;
  }
  if ($("#todayNotes")) $("#todayNotes").value = notes;

  renderOffers();
  renderTodaySummary(today);
  renderWeekStrip();
  renderHoursEditor();
}

function renderTodaySummary(today) {
  const detail = state.today?.details?.notes || "No additional notes have been added for today.";
  $("#todaySummary").innerHTML = `
    <div class="today-card-item">
      <span class="today-icon">◷</span>
      <span><strong>${escapeHtml(today.label)}</strong><small>${escapeHtml(today.source)}</small></span>
    </div>
    <div class="today-card-item">
      <span class="today-icon">✎</span>
      <span><strong>Shop note</strong><small>${escapeHtml(detail)}</small></span>
    </div>`;
}

function offerMarkup(offer, managed = false) {
  const title = escapeHtml(offer.title || "Untitled offer");
  const description = escapeHtml(offer.description || "");
  if (!managed) {
    return `<div class="offer-preview">
      <span class="offer-tag-icon">％</span>
      <span class="offer-preview-copy"><strong>${title}</strong><small>${description}</small></span>
    </div>`;
  }
  const id = escapeHtml(offer.id || "");
  return `<div class="managed-offer">
    <span class="offer-tag-icon">％</span>
    <div class="managed-offer-main"><strong>${title}</strong><p>${description}</p></div>
    <div class="offer-actions">
      <button data-action="edit-offer" data-id="${id}">Edit</button>
      <button class="delete-action" data-action="delete-offer" data-id="${id}">Delete</button>
    </div>
  </div>`;
}

function renderOffers() {
  const preview = $("#overviewOffers");
  const managed = $("#offerList");
  if (!state.offers.length) {
    const result = "No offers saved yet. Add one to make it available to your customer bot.";
    preview.innerHTML = `<div class="empty-inline">${result}</div>`;
    managed.innerHTML = `<div class="empty-state">${result}</div>`;
    return;
  }
  preview.innerHTML = state.offers.slice(0, 3).map((offer) => offerMarkup(offer)).join("");
  managed.innerHTML = state.offers.map((offer) => offerMarkup(offer, true)).join("");
}

function renderWeekStrip() {
  const today = todayKey();
  if (!state.schedule) {
    $("#weekStrip").innerHTML = '<div class="empty-inline">Working hours are not configured yet.</div>';
    return;
  }
  $("#weekStrip").innerHTML = DAYS.map(([key, short]) => {
    const day = state.schedule[key];
    if (!day) return `<div class="week-day"><strong>${short}</strong><span>Not set</span></div>`;
    if (day.closed) return `<div class="week-day closed${key === today ? " today" : ""}"><strong>${short}</strong><span>Closed</span></div>`;
    const hours = day.opening_time && day.closing_time
      ? `${formatTime(day.opening_time)} – ${formatTime(day.closing_time)}`
      : "Not set";
    return `<div class="week-day${key === today ? " today" : ""}"><strong>${short}</strong><span>${escapeHtml(hours)}</span></div>`;
  }).join("");
}

function renderHoursEditor() {
  $("#hoursEditor").innerHTML = DAYS.map(([key, short]) => {
    const day = state.schedule?.[key] || {};
    const open = String(day.opening_time || "").slice(0, 5);
    const close = String(day.closing_time || "").slice(0, 5);
    const closed = Boolean(day.closed);
    return `<div class="hours-row" data-hours-day="${key}">
      <strong>${short}</strong>
      <label class="closed-toggle"><input type="checkbox" data-closed ${closed ? "checked" : ""} /><span>Closed</span></label>
      <label class="time-field"><span class="sr-only">${short} opening time</span><input type="time" data-open value="${open}" ${closed ? "disabled" : ""} /></label>
      <span class="hours-dash">to</span>
      <label class="time-field"><span class="sr-only">${short} closing time</span><input type="time" data-close value="${close}" ${closed ? "disabled" : ""} /></label>
    </div>`;
  }).join("");
}

function showModal(id) {
  const modal = document.getElementById(id);
  modal.classList.remove("hidden");
  const focusTarget = $("input:not([type=hidden]), textarea", modal);
  window.setTimeout(() => focusTarget?.focus(), 30);
}

function hideModal(id) {
  document.getElementById(id).classList.add("hidden");
}

function openSettings() {
  $("#publicApiUrl").value = state.publicUrl;
  $("#adminApiUrl").value = state.adminUrl;
  $("#adminToken").value = state.adminToken;
  showModal("settingsModal");
}

function openOfferEditor(offer = null) {
  const form = $("#offerForm");
  form.reset();
  state.offerEditingId = offer?.id || "";
  form.elements.namedItem("id").value = state.offerEditingId;
  form.elements.namedItem("title").value = offer?.title || "";
  form.elements.namedItem("description").value = offer?.description || "";
  $("#offerModalTitle").textContent = state.offerEditingId ? "Edit offer" : "Add an offer";
  showModal("offerModal");
}

async function saveOffer(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const data = Object.fromEntries(new FormData(form).entries());
  const payload = JSON.stringify({ title: data.title.trim(), description: data.description.trim() });
  const path = state.offerEditingId ? `/admin/offers/${encodeURIComponent(state.offerEditingId)}` : "/admin/offers";
  const method = state.offerEditingId ? "PUT" : "POST";
  const submit = $('button[type="submit"]', form);
  submit.disabled = true;
  try {
    await apiRequest(state.adminUrl, path, { method, body: payload }, true);
    hideModal("offerModal");
    await refreshBusinessData();
    setToast(state.offerEditingId ? "Offer updated." : "Offer added.");
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

async function deleteOffer(id) {
  if (!window.confirm("Delete this offer? Customers will no longer see it.")) return;
  try {
    await apiRequest(state.adminUrl, `/admin/offers/${encodeURIComponent(id)}`, { method: "DELETE" }, true);
    await refreshBusinessData();
    setToast("Offer deleted.");
  } catch (error) {
    setToast(error.message, "error");
  }
}

async function saveToday(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const openingTime = $("#todayOpen").value;
  const closingTime = $("#todayClose").value;
  const closed = $("#todayClosed").checked;
  if (!closed && Boolean(openingTime) !== Boolean(closingTime)) {
    setToast("Enter both opening and closing times, or leave both blank.", "error");
    return;
  }
  if (closed && (openingTime || closingTime)) {
    setToast("Clear the opening and closing times when marking the shop closed.", "error");
    return;
  }
  const payload = {
    business_date: $("#businessDate").value,
    opening_time: openingTime || null,
    closing_time: closingTime || null,
    details: { notes: $("#todayNotes").value.trim(), closed },
  };
  const submit = $('button[type="submit"]', form);
  submit.disabled = true;
  try {
    state.today = await apiRequest(state.adminUrl, "/admin/today", {
      method: "PUT",
      body: JSON.stringify(payload),
    }, true);
    renderBusinessData();
    setToast("Today’s business information saved.");
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

async function saveHours(event) {
  event.preventDefault();
  const schedule = {};
  for (const [key] of DAYS) {
    const row = $(`[data-hours-day="${key}"]`);
    const closed = $("[data-closed]", row).checked;
    const openingTime = $("[data-open]", row).value;
    const closingTime = $("[data-close]", row).value;
    if (!closed && (!openingTime || !closingTime)) {
      setToast(`Set opening and closing times for ${key}, or mark it closed.`, "error");
      return;
    }
    if (!closed && closingTime <= openingTime) {
      setToast(`Closing time must be later than opening time on ${key}.`, "error");
      return;
    }
    schedule[key] = closed
      ? { closed: true, opening_time: null, closing_time: null }
      : { closed: false, opening_time: openingTime, closing_time: closingTime };
  }

  const submit = $('button[type="submit"]', event.currentTarget);
  submit.disabled = true;
  try {
    const result = await apiRequest(state.adminUrl, "/admin/working-hours", {
      method: "PUT",
      body: JSON.stringify({ schedule }),
    }, true);
    state.schedule = result.schedule || schedule;
    renderBusinessData();
    setToast("Weekly working hours saved.");
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

async function submitAppointment(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = $('button[type="submit"]', form);
  submit.disabled = true;
  const payload = Object.fromEntries(new FormData(form).entries());
  try {
    const result = await apiRequest(state.publicUrl, "/appointments", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    $("#appointmentResult").innerHTML = `
      <span class="result-symbol">✓</span>
      <span>Request <strong>#${escapeHtml(result.appointment_id)}</strong> received. It is <strong>pending shop confirmation</strong>.</span>`;
    setToast("Appointment request submitted. The shop still needs to confirm it.");
    form.reset();
    $("input[name='preferred_date']", form).min = currentDateInputValue();
    await Promise.all([loadAdminAppointments(), refreshCustomerData()]);
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

function clientMarkup(client) {
  const selected = client.id === state.selectedClient;
  const name = client.customer_name || "Unnamed customer";
  const activity = `${client.case_count} case${client.case_count === 1 ? "" : "s"} · ${client.payment_count} payment${client.payment_count === 1 ? "" : "s"}`;
  const initials = name === "Unnamed customer" ? "?" : name.split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
  return `<button class="client-card${selected ? " selected" : ""}" data-client-id="${client.id}">
    <span class="avatar">${escapeHtml(initials)}</span>
    <span class="client-card-copy"><strong>${escapeHtml(name)}</strong><small>${escapeHtml(client.phone)} · ${escapeHtml(activity)}</small></span>
  </button>`;
}

function renderClients() {
  const search = ($("#clientSearch").value || "").trim().toLowerCase();
  const filtered = state.clients.filter((client) => {
    const matchesText = `${client.customer_name || ""} ${client.phone}`.toLowerCase().includes(search);
    const matchesType = state.clientFilter === "all"
      || (state.clientFilter === "cases" && client.case_count > 0)
      || (state.clientFilter === "payments" && client.payment_count > 0);
    return matchesText && matchesType;
  });
  $("#clientList").innerHTML = filtered.length
    ? filtered.map(clientMarkup).join("")
    : '<div class="empty-inline">No customers match. Add a customer by phone or submit an appointment.</div>';

  renderCustomerDetail();
}

function renderCustomerDetail() {
  const detail = $("#clientDetail");
  if (!state.adminToken) {
    detail.innerHTML = '<div class="crm-placeholder">Enter the admin API token in Settings to view and manage customer records.</div>';
    return;
  }
  const customer = state.customerProfile?.id === state.selectedClient
    ? state.customerProfile
    : state.clients.find((item) => item.id === state.selectedClient);
  if (!customer) {
    detail.innerHTML = '<div class="crm-placeholder">Select a customer, add one by phone, or submit an appointment request.</div>';
    return;
  }
  if (!Array.isArray(customer.cases) || !Array.isArray(customer.payments)) {
    detail.innerHTML = '<div class="crm-placeholder">Loading customer history…</div>';
    return;
  }

  const name = customer.customer_name || "Unnamed customer";
  const initials = name === "Unnamed customer" ? "?" : name.split(/\s+/).slice(0, 2).map((part) => part[0]).join("").toUpperCase();
  const caseOptions = customer.cases.map((item) => (
    `<option value="${item.id}">Case #${item.id} · ${escapeHtml(item.laptop_model)}</option>`
  )).join("");
  const cases = customer.cases.length
    ? customer.cases.map((item) => `
      <article class="crm-history-card">
        <div><strong>Case #${item.id} · ${escapeHtml(item.laptop_model)}</strong><span class="status-tag neutral-tag">${escapeHtml(item.status)}</span></div>
        <p>${escapeHtml(item.issue)}</p>
        <small>Preferred: ${escapeHtml(item.preferred_date || "—")} at ${escapeHtml(item.preferred_time || "—")} · Created ${escapeHtml(item.created_at || "—")}</small>
      </article>`).join("")
    : '<p class="muted small-text">No appointment cases recorded.</p>';
  const payments = customer.payments.length
    ? customer.payments.map((item) => `
      <article class="crm-history-card">
        <div><strong>${escapeHtml(item.currency)} ${escapeHtml(item.amount)}</strong><small>Payment #${item.id}</small></div>
        <p>${escapeHtml(item.note || "Payment logged by admin.")}</p>
        <small>${escapeHtml(item.paid_at || "—")}${item.appointment_id ? ` · Linked to case #${item.appointment_id}` : ""}</small>
      </article>`).join("")
    : '<p class="muted small-text">No payments logged.</p>';

  detail.innerHTML = `
    <div class="client-profile-head">
      <span class="avatar">${escapeHtml(initials)}</span>
      <div><h2>${escapeHtml(name)}</h2><p>${escapeHtml(customer.phone)}</p></div>
      <span class="status-tag neutral-tag">${customer.case_count} cases · ${customer.payment_count} payments</span>
    </div>
    <section class="crm-history-section"><h3>Appointment and repair history</h3>${cases}</section>
    <section class="crm-history-section"><h3>Payments</h3>${payments}</section>
    <form id="paymentForm" class="crm-payment-form">
      <h3>Log a payment</h3>
      <div class="crm-payment-fields">
        <label class="field"><span>Amount</span><input name="amount" type="number" min="0.01" step="0.01" required /></label>
        <label class="field"><span>Currency code</span><input name="currency" type="text" minlength="3" maxlength="3" pattern="[A-Za-z]{3}" required placeholder="e.g. INR" /></label>
      </div>
      <label class="field"><span>Related case <small>(optional)</small></span><select name="appointment_id"><option value="">General payment</option>${caseOptions}</select></label>
      <label class="field"><span>Note <small>(optional)</small></span><input name="note" type="text" maxlength="500" placeholder="Repair payment, part purchase…" /></label>
      <button class="button button-primary" type="submit">Save payment</button>
    </form>`;
}

async function refreshCustomerData(showMessage = false) {
  if (!$("#clientList")) return;
  if (!state.adminToken) {
    state.clients = [];
    state.customerProfile = null;
    state.selectedClient = null;
    renderClients();
    return;
  }
  try {
    state.clients = await apiRequest(state.adminUrl, "/admin/customers", {}, true);
    if (!state.clients.some((client) => client.id === state.selectedClient)) {
      state.selectedClient = state.clients[0]?.id ?? null;
    }
    state.customerProfile = null;
    renderClients();
    if (state.selectedClient !== null) await loadCustomerProfile(state.selectedClient);
    if (showMessage) setToast("Customer records refreshed.");
  } catch (error) {
    $("#clientList").innerHTML = `<div class="empty-inline">Could not load customers: ${escapeHtml(error.message)}</div>`;
    $("#clientDetail").innerHTML = '<div class="crm-placeholder">Customer records could not be loaded.</div>';
    if (showMessage) setToast(error.message, "error");
  }
}

async function loadCustomerProfile(customerId) {
  state.customerProfile = null;
  renderCustomerDetail();
  try {
    state.customerProfile = await apiRequest(
      state.adminUrl,
      `/admin/customers/${customerId}`,
      {},
      true,
    );
    renderCustomerDetail();
  } catch (error) {
    $("#clientDetail").innerHTML = `<div class="crm-placeholder">Could not load customer history: ${escapeHtml(error.message)}</div>`;
  }
}

async function saveCustomer(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = $('button[type="submit"]', form);
  submit.disabled = true;
  const payload = Object.fromEntries(new FormData(form).entries());
  if (!payload.customer_name) delete payload.customer_name;
  try {
    const customer = await apiRequest(
      state.adminUrl,
      "/admin/customers",
      { method: "POST", body: JSON.stringify(payload) },
      true,
    );
    form.reset();
    await refreshCustomerData();
    state.selectedClient = customer.id;
    await loadCustomerProfile(customer.id);
    renderClients();
    setToast("Customer saved.");
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

async function saveCustomerPayment(event) {
  event.preventDefault();
  const customerId = state.selectedClient;
  if (!customerId) return;
  const form = event.currentTarget;
  const submit = $('button[type="submit"]', form);
  submit.disabled = true;
  const payload = Object.fromEntries(new FormData(form).entries());
  if (!payload.appointment_id) delete payload.appointment_id;
  if (!payload.note) delete payload.note;
  try {
    await apiRequest(
      state.adminUrl,
      `/admin/customers/${customerId}/payments`,
      { method: "POST", body: JSON.stringify(payload) },
      true,
    );
    await refreshCustomerData();
    setToast("Payment recorded.");
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

function addChatMessage(container, text, direction = "incoming") {
  const message = document.createElement("div");
  message.className = `message-bubble ${direction}`;
  const content = document.createElement("span");
  content.textContent = text;
  message.append(content);
  const time = document.createElement("time");
  time.textContent = new Intl.DateTimeFormat("en", { hour: "numeric", minute: "2-digit" }).format(new Date());
  message.append(time);
  container.append(message);
  container.scrollTop = container.scrollHeight;
  return message;
}

function ownerDemoReply(message) {
  if (/offer/i.test(message)) return "Preview only: I didn’t change the saved offers. Open Business Manager to add or edit a live offer.";
  if (/hour|closed|open/i.test(message)) return "Preview only: no schedule was changed. Open Business Manager to update the weekly hours.";
  return "This owner-chat screen is a preview. No WhatsApp message was sent and no business data was changed.";
}

function submitOwnerChat(message) {
  const trimmed = message.trim();
  if (!trimmed) return;
  const container = $("#ownerChatMessages");
  addChatMessage(container, trimmed, "outgoing");
  window.setTimeout(() => addChatMessage(container, ownerDemoReply(trimmed)), 280);
}

function setSimulatorBusy(isBusy) {
  state.simulatorBusy = isBusy;
  $$(".prompt-chip").forEach((button) => { button.disabled = isBusy; });
  $('input[name="message"]', $("#simulatorForm")).disabled = isBusy;
}

async function consumeAgentStream(prompt, responseBubble) {
  const response = await fetch(endpointUrl(state.publicUrl, "/chat/stream"), {
    method: "POST",
    headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
    body: JSON.stringify({ conversation_id: state.conversationId, message: prompt }),
  });
  if (!response.ok) {
    const body = await response.text();
    throw new Error(body || `Chat request failed with status ${response.status}.`);
  }
  if (!response.body) throw new Error("The browser does not support streamed responses.");

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  const content = $("span", responseBubble);
  let buffer = "";
  let receivedText = false;
  const handleEvent = (frame) => {
    const data = frame.split("\n")
      .filter((line) => line.startsWith("data:"))
      .map((line) => line.slice(5).replace(/^ /, ""))
      .join("\n");
    if (!data) return;
    const event = JSON.parse(data);
    if (event.type === "reset") {
      content.textContent = "";
      content.classList.remove("stream-status");
      receivedText = false;
    } else if (event.type === "status") {
      content.textContent = event.text;
      content.classList.add("stream-status");
    } else if (event.type === "delta") {
      if (content.classList.contains("stream-status")) {
        content.textContent = "";
        content.classList.remove("stream-status");
      }
      content.textContent += event.text;
      receivedText = true;
    } else if (event.type === "error") {
      throw new Error(event.message);
    }
    const container = $("#simulatorMessages");
    container.scrollTop = container.scrollHeight;
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const frames = buffer.split("\n\n");
      buffer = frames.pop() || "";
      frames.forEach(handleEvent);
      if (done) {
        if (buffer) handleEvent(buffer);
        break;
      }
    }
    if (!receivedText) {
      content.textContent = "The assistant returned an empty response.";
      content.classList.remove("stream-status");
    }
  } finally {
    reader.releaseLock();
  }
}

async function flushSimulatorMessages() {
  if (state.simulatorBusy || !state.pendingChatMessages.length) return;
  window.clearTimeout(state.chatDebounceTimer);
  window.clearTimeout(state.chatMaxWaitTimer);
  state.chatDebounceTimer = null;
  state.chatMaxWaitTimer = null;
  const prompt = state.pendingChatMessages.splice(0).join("\n");
  setSimulatorBusy(true);
  const responseBubble = addChatMessage($("#simulatorMessages"), "");
  const responseText = $("span", responseBubble);
  responseText.textContent = "Thinking…";
  responseText.classList.add("stream-status");
  try {
    await consumeAgentStream(prompt, responseBubble);
  } catch (error) {
    responseText.textContent = `I couldn’t complete that request: ${error.message}`;
    responseText.classList.remove("stream-status");
  } finally {
    setSimulatorBusy(false);
    if (state.pendingChatMessages.length) scheduleSimulatorFlush();
  }
}

function scheduleSimulatorFlush() {
  if (!state.chatMaxWaitTimer) {
    state.chatMaxWaitTimer = window.setTimeout(flushSimulatorMessages, 2000);
  }
  window.clearTimeout(state.chatDebounceTimer);
  state.chatDebounceTimer = window.setTimeout(flushSimulatorMessages, 800);
}

function answerSimulator(text) {
  const prompt = text.trim();
  if (!prompt) return;
  addChatMessage($("#simulatorMessages"), prompt, "outgoing");
  state.pendingChatMessages.push(prompt);
  if (state.simulatorBusy) return;
  scheduleSimulatorFlush();
}

function initializeEventHandlers() {
  document.addEventListener("click", (event) => {
    const pageButton = event.target.closest("[data-page]");
    if (pageButton) {
      event.preventDefault();
      setPage(pageButton.dataset.page);
      return;
    }

    const clientButton = event.target.closest("[data-client-id]");
    if (clientButton) {
      state.selectedClient = Number(clientButton.dataset.clientId);
      renderClients();
      loadCustomerProfile(state.selectedClient);
      return;
    }

    const filter = event.target.closest("[data-filter]");
    if (filter) {
      state.clientFilter = filter.dataset.filter;
      $$(".filter-chip").forEach((button) => button.classList.toggle("selected", button === filter));
      renderClients();
      return;
    }

    const prompt = event.target.closest("[data-prompt]");
    if (prompt) {
      answerSimulator(prompt.dataset.prompt);
      return;
    }

    const command = event.target.closest("[data-command]");
    if (command) {
      submitOwnerChat(command.dataset.command);
      return;
    }

    const action = event.target.closest("[data-action]")?.dataset.action;
    if (!action) return;
    if (action === "settings") openSettings();
    if (action === "close-settings") hideModal("settingsModal");
    if (action === "close-offer") hideModal("offerModal");
    if (action === "new-offer") openOfferEditor();
    if (action === "refresh") refreshBusinessData(true);
    if (action === "refresh-customers") refreshCustomerData(true);
    if (action === "clear-simulator") {
      window.clearTimeout(state.chatDebounceTimer);
      window.clearTimeout(state.chatMaxWaitTimer);
      state.chatDebounceTimer = null;
      state.chatMaxWaitTimer = null;
      state.pendingChatMessages = [];
      state.conversationId = crypto.randomUUID();
      sessionStorage.setItem("repairConversationId", state.conversationId);
      $("#simulatorMessages").innerHTML = '<div class="date-divider"><span>Today</span></div>';
      addChatMessage($("#simulatorMessages"), "Conversation cleared. Ask about repairs, services, offers, or shop hours.", "incoming");
    }
    if (action === "edit-offer") {
      const offer = state.offers.find((item) => item.id === event.target.closest("[data-id]")?.dataset.id);
      if (offer) openOfferEditor(offer);
    }
    if (action === "delete-offer") deleteOffer(event.target.closest("[data-id]")?.dataset.id || "");
  });

  $("#settingsForm").addEventListener("submit", (event) => {
    event.preventDefault();
    state.publicUrl = $("#publicApiUrl").value.trim().replace(/\/+$/, "");
    state.adminUrl = $("#adminApiUrl").value.trim().replace(/\/+$/, "");
    state.adminToken = $("#adminToken").value.trim();
    localStorage.setItem("repairPublicApiUrl", state.publicUrl);
    localStorage.setItem("repairAdminApiUrl", state.adminUrl);
    if (state.adminToken) sessionStorage.setItem("repairAdminToken", state.adminToken);
    else sessionStorage.removeItem("repairAdminToken");
    $("#adminConnectionLabel").textContent = state.adminToken ? "Token configured" : "Token required";
    hideModal("settingsModal");
    refreshBusinessData(true);
  });
  $("#offerForm").addEventListener("submit", saveOffer);
  $("#customerForm").addEventListener("submit", saveCustomer);
  document.addEventListener("submit", (event) => {
    if (event.target.id === "paymentForm") saveCustomerPayment(event);
  });
  $("#todayForm").addEventListener("submit", saveToday);
  $("#todayClosed").addEventListener("change", (event) => {
    $("#todayOpen").disabled = event.currentTarget.checked;
    $("#todayClose").disabled = event.currentTarget.checked;
    if (event.currentTarget.checked) {
      $("#todayOpen").value = "";
      $("#todayClose").value = "";
    }
  });
  $("#hoursForm").addEventListener("submit", saveHours);
  $("#appointmentForm").addEventListener("submit", submitAppointment);
  $("#appointmentForm input[name='preferred_date']").min = currentDateInputValue();
  $("#clientSearch").addEventListener("input", renderClients);
  $("#ownerChatForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $('input[name="message"]', event.currentTarget);
    submitOwnerChat(input.value);
    input.value = "";
  });
  $("#simulatorForm").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = $('input[name="message"]', event.currentTarget);
    answerSimulator(input.value);
    input.value = "";
  });

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      hideModal("settingsModal");
      hideModal("offerModal");
    }
  });
}

async function loadAdminAppointments() {
  const container = document.getElementById("adminAppointmentsList");
  if (!container) return;
  if (!state.adminToken) {
    container.innerHTML = '<p class="muted small-text">Enter Admin API token in Settings to view requests.</p>';
    return;
  }
  try {
    const items = await apiRequest(state.adminUrl, "/admin/appointments", {
      headers: { Authorization: `Bearer ${state.adminToken}` },
    });
    if (!items.length) {
      container.innerHTML = '<p class="muted small-text">No appointment requests yet.</p>';
      return;
    }
    container.innerHTML = items
      .map(
        (item) => `
      <div class="offer-card" style="margin-bottom: 10px;">
        <div>
          <strong>#${item.id} · ${item.customer_name}</strong> (${item.phone_number})<br/>
          <span class="small-text muted">${item.laptop_model} — ${item.issue_description}</span><br/>
          <span class="small-text">📅 ${item.preferred_date} at ${item.preferred_time} · <strong>${item.status}</strong></span>
        </div>
        <div style="display:flex; gap:6px; margin-top:8px;">
          <button class="button button-primary" type="button" onclick="updateAppointmentStatus(${item.id}, 'confirmed')">Accept</button>
          <button class="button button-ghost" type="button" onclick="updateAppointmentStatus(${item.id}, 'rejected')">Reject</button>
        </div>
      </div>`
      )
      .join("");
  } catch (err) {
    container.innerHTML = `<p class="muted small-text">Could not load appointments: ${err.message}</p>`;
  }
}

async function updateAppointmentStatus(id, status) {
  await apiRequest(state.adminUrl, `/admin/appointments/${id}`, {
    method: "PUT",
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${state.adminToken}`,
    },
    body: JSON.stringify({ status }),
  });
  await Promise.all([loadAdminAppointments(), refreshCustomerData()]);
}

window.updateAppointmentStatus = updateAppointmentStatus;
document.getElementById("refreshAppointmentsBtn")?.addEventListener("click", loadAdminAppointments);

initializeEventHandlers();
renderClients();
refreshBusinessData();
loadAdminAppointments();
