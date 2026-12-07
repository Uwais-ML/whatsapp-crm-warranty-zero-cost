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
  publicUrl: localStorage.getItem("repairPublicApiUrl") || (window.location.port === "5173" ? "http://localhost:8000" : window.location.origin),
  adminUrl: localStorage.getItem("repairAdminApiUrl") || "http://localhost:8001",
  adminToken: sessionStorage.getItem("repairAdminToken") || "",
  offers: [],
  today: null,
  schedule: null,
  catalog: [],
  simulatorCustomers: [],
  simulatorDate: "",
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
  templates: [],
  selectedTemplateKey: "",
  templateEditorButtons: [],
  templateIsNew: false,
  broadcastAudience: [],
  broadcastSelectedPhones: new Set(),
  broadcastHistory: [],
  welcomeTemplate: null,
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
    catalog: "Live stock & catalog",
    business: "Business manager",
    appointments: "Appointments",
    crm: "Customer CRM",
    warranties: "Warranty lab",
    "owner-chat": "Owner chat",
    simulator: "Bot simulator",
    broadcasts: "Broadcasts",
  })[page] || "Overview";
  if (page === "crm") refreshCustomerData();
  if (page === "catalog") loadCatalog();
  if (page === "simulator") loadSimulatorCustomers();
  if (page === "broadcasts") loadBroadcastsData();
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

async function loadCatalog(showMessage = false) {
  try {
    const rows = await apiRequest(state.publicUrl, "/catalog");
    state.catalog = Array.isArray(rows) ? rows : [];
    const navCount = $("#navCatalogCount");
    const pageCount = $("#catalogPageCount");
    if (navCount) navCount.textContent = String(state.catalog.length);
    if (pageCount) pageCount.textContent = String(state.catalog.length);
    const brandSelect = $("#catalogBrandFilter");
    if (brandSelect) {
      const current = brandSelect.value || "all";
      const brands = [...new Set(state.catalog.map((item) => item.brand))].sort();
      brandSelect.innerHTML = `<option value="all">All brands (${brands.length})</option>` +
        brands.map((brand) => `<option value="${escapeHtml(brand)}">${escapeHtml(brand)}</option>`).join("");
      brandSelect.value = brands.includes(current) ? current : "all";
    }
    renderCatalogTable();
    if (showMessage) setToast("Laptop catalog refreshed.");
  } catch (error) {
    const body = $("#catalogTableBody");
    if (body) body.innerHTML = `<tr><td colspan="9" class="empty-inline">${escapeHtml(error.message)}</td></tr>`;
    if (showMessage) setToast(error.message, "error");
  }
}

function renderCatalogTable() {
  const body = $("#catalogTableBody");
  if (!body) return;
  const query = ($("#catalogSearch")?.value || "").toLowerCase().trim();
  const budget = $("#catalogBudgetFilter")?.value || "all";
  const brand = $("#catalogBrandFilter")?.value || "all";

  const filtered = state.catalog.filter((item) => {
    if (brand !== "all" && item.brand !== brand) return false;
    if (budget === "13-20" && (item.rate6m < 13000 || item.rate6m > 20000)) return false;
    if (budget === "20-30" && (item.rate6m <= 20000 || item.rate6m > 30000)) return false;
    if (budget === "30-40" && (item.rate6m <= 30000 || item.rate6m > 40000)) return false;
    if (budget === "40+" && item.rate6m <= 40000) return false;
    if (query) {
      const hay = `${item.brand} ${item.model} ${item.processor} ${item.ram} ${item.ssd} ${item.screen} ${item.graphics}`.toLowerCase();
      if (!query.split(/\s+/).every((tok) => hay.includes(tok))) return false;
    }
    return true;
  });

  if (!filtered.length) {
    body.innerHTML = '<tr><td colspan="9" class="empty-inline">No matching laptops in stock.</td></tr>';
    return;
  }

  const fmt = (num) => `₹${Number(num).toLocaleString("en-IN")}`;
  body.innerHTML = filtered.slice(0, 150).map((item) => `
    <tr>
      <td><strong>${escapeHtml(item.brand)}</strong></td>
      <td>${escapeHtml(item.model)}</td>
      <td>${escapeHtml(item.processor)}</td>
      <td>${escapeHtml(item.ram)} / ${escapeHtml(item.ssd)}</td>
      <td>${escapeHtml(item.screen)}</td>
      <td>${escapeHtml(String(item.qty))}</td>
      <td><strong>${fmt(item.rate6m)}</strong></td>
      <td>${fmt(item.rate18m)}</td>
      <td>${fmt(item.rate36m)}</td>
    </tr>
  `).join("");
}

async function loadSimulatorCustomers() {
  const select = $("#simulatorCustomerSelect");
  if (!select) return;
  try {
    const data = await apiRequest(state.publicUrl, "/simulator/customers");
    state.simulatorCustomers = data.customers || [];
    state.simulatorDate = data.simulation_date || "";
    const badge = $("#simulatorDateBadge");
    if (badge && state.simulatorDate) {
      badge.textContent = `Bot date: ${state.simulatorDate}`;
    }
    const previous = select.value;
    select.innerHTML = '<option value="">Guest (General chat)</option>' +
      state.simulatorCustomers.map((c) =>
        `<option value="${escapeHtml(c.conversation_id)}">${escapeHtml(c.customer_name)} (${escapeHtml(c.phone_number)}) — ${escapeHtml(c.device_model)}</option>`
      ).join("");
    if (previous && state.simulatorCustomers.some((c) => c.conversation_id === previous)) {
      select.value = previous;
      await loadCustomerInbox(previous);
    }
  } catch (error) {
    const meta = $("#simulatorProfileMeta");
    if (meta) meta.textContent = `Could not load customer profiles: ${error.message}`;
  }
}

async function loadCustomerInbox(conversationId) {
  const container = $("#simulatorMessages");
  const meta = $("#simulatorProfileMeta");
  if (!conversationId) {
    state.conversationId = sessionStorage.getItem("repairGuestConversationId") || crypto.randomUUID();
    sessionStorage.setItem("repairGuestConversationId", state.conversationId);
    sessionStorage.setItem("repairConversationId", state.conversationId);
    if (meta) meta.textContent = "Browsing as guest. Select a customer to view their inbox & warranty alerts.";
    container.innerHTML = '<div class="date-divider"><span>Today</span></div>';
    renderSimulatorWelcome(container);
    return;
  }

  state.conversationId = conversationId;
  sessionStorage.setItem("repairConversationId", conversationId);
  const customer = state.simulatorCustomers.find((c) => c.conversation_id === conversationId);
  if (meta && customer) {
    meta.textContent = `${customer.customer_name} · ${customer.device_model} · Warranty expires ${customer.warranty_expires_at || "N/A"}`;
  }

  try {
    const inbox = await apiRequest(state.publicUrl, `/simulator/inbox/${conversationId}`);
    const messages = inbox.messages || [];
    container.innerHTML = `<div class="date-divider"><span>${escapeHtml(state.simulatorDate || "Inbox")}</span></div>`;
    if (!messages.length) {
      await renderSimulatorWelcome(container, customer ? `Hi ${customer.customer_name}! ` : "", inbox.welcome || null);
      return;
    }
    messages.forEach((msg) => {
      if (msg.role !== "user" && Array.isArray(msg.buttons) && msg.buttons.length) {
        addBotQuickMenuBubble(container, msg.content, msg.buttons);
      } else {
        addChatMessage(container, msg.content, msg.role === "user" ? "outgoing" : "incoming");
      }
    });
  } catch (error) {
    container.innerHTML = '<div class="date-divider"><span>Inbox</span></div>';
    addChatMessage(container, `Could not load inbox: ${error.message}`, "incoming");
  }
}

function attachQuickReplyButtons(bubble, buttons = []) {
  if (!Array.isArray(buttons) || !buttons.length) return;
  const existing = $(".wa-quick-buttons", bubble);
  if (existing) existing.remove();
  const wrap = document.createElement("div");
  wrap.className = "wa-quick-buttons";
  buttons.forEach((btn) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "wa-quick-btn";
    button.dataset.waAction = btn.id;
    button.dataset.waLabel = btn.title;
    button.textContent = btn.title;
    wrap.append(button);
  });
  const timeEl = $("time", bubble);
  bubble.insertBefore(wrap, timeEl);
}

function addBotQuickMenuBubble(container, text, buttons = []) {
  const bubble = addChatMessage(container, text, "incoming");
  attachQuickReplyButtons(bubble, buttons);
  container.scrollTop = container.scrollHeight;
  return bubble;
}

async function renderSimulatorWelcome(container, prefix = "", welcomeData = null) {
  let welcome = welcomeData;
  if (!welcome) {
    try {
      welcome = await apiRequest(state.publicUrl, "/simulator/welcome");
      state.welcomeTemplate = welcome;
    } catch {
      welcome = state.welcomeTemplate || {
        content: "Welcome to Expert IT Solution! 💻\nHow can we help you today? Tap an option below or type your question:",
        buttons: [
          { id: "buy_laptop", title: "💻 Buy a Laptop" },
          { id: "repair_service", title: "🛠️ Repair / Service" },
          { id: "inquire", title: "💬 Inquire" },
        ],
      };
    }
  }
  const text = prefix && !String(welcome.content || "").startsWith(prefix)
    ? `${prefix}${welcome.content}`
    : welcome.content;
  addBotQuickMenuBubble(container, text, welcome.buttons || []);
}

function handleQuickReplyAction(actionId, label) {
  const knownActionIds = new Set([
    "schedule_checkup",
    "buy_laptop",
    "repair_service",
    "inquire",
    "inquire_hours",
    "inquire_offers",
    "inquire_status",
    "repair_status",
    "budget_13_20",
    "budget_20_30",
    "budget_30_40",
  ]);
  const promptToSend = knownActionIds.has(actionId) ? actionId : (label || actionId);
  answerSimulator(promptToSend, label || actionId);
}

async function refreshBusinessData(showMessage = false) {
  loadAdminAppointments();
  refreshCustomerData();
  loadCatalog();
  loadBroadcastsData();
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
    } else if (event.type === "buttons") {
      attachQuickReplyButtons(responseBubble, event.buttons || []);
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
    responseText.textContent = "We’re having trouble right now—please contact Expert IT Solution directly and our team will be happy to help.";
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

function answerSimulator(text, displayLabel = null) {
  const prompt = String(text || "").trim();
  if (!prompt) return;
  addChatMessage($("#simulatorMessages"), displayLabel || prompt, "outgoing");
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

    const waBtn = event.target.closest("[data-wa-action]");
    if (waBtn) {
      handleQuickReplyAction(waBtn.dataset.waAction, waBtn.dataset.waLabel);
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
    if (action === "refresh-catalog") loadCatalog(true);
    if (action === "refresh-customers") refreshCustomerData(true);
    if (action === "refresh-broadcasts") loadBroadcastsData(true);
    if (action === "new-template") startNewTemplate();
    if (action === "clear-simulator") {
      window.clearTimeout(state.chatDebounceTimer);
      window.clearTimeout(state.chatMaxWaitTimer);
      state.chatDebounceTimer = null;
      state.chatMaxWaitTimer = null;
      state.pendingChatMessages = [];
      const select = $("#simulatorCustomerSelect");
      if (select) select.value = "";
      state.conversationId = crypto.randomUUID();
      sessionStorage.setItem("repairGuestConversationId", state.conversationId);
      sessionStorage.setItem("repairConversationId", state.conversationId);
      const meta = $("#simulatorProfileMeta");
      if (meta) meta.textContent = "Browsing as guest. Select a customer to view their inbox & warranty alerts.";
      $("#simulatorMessages").innerHTML = '<div class="date-divider"><span>Today</span></div>';
      renderSimulatorWelcome($("#simulatorMessages"));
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
  $("#catalogSearch")?.addEventListener("input", renderCatalogTable);
  $("#catalogBudgetFilter")?.addEventListener("change", renderCatalogTable);
  $("#catalogBrandFilter")?.addEventListener("change", renderCatalogTable);
  $("#simulatorCustomerSelect")?.addEventListener("change", (event) => {
    loadCustomerInbox(event.currentTarget.value);
  });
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

function sampleRenderedText(body = "") {
  return String(body)
    .replace(/\{customer_name\}/g, "Vikram Joshi")
    .replace(/\{device_model\}/g, "Acer Swift Go")
    .replace(/\{days_remaining\}/g, "4")
    .replace(/\{day_label\}/g, "days")
    .replace(/\{expiry\}/g, "12/12/2026");
}

function renderTemplateList() {
  const container = $("#templateList");
  const select = $("#broadcastTemplateSelect");
  if (!container) return;
  if (!state.adminToken) {
    container.innerHTML = '<div class="empty-inline">Add the Admin API token in Settings to manage templates.</div>';
    if (select) select.innerHTML = '<option value="">Admin token required</option>';
    return;
  }
  if (!state.templates.length) {
    container.innerHTML = '<div class="empty-inline">No templates found.</div>';
    if (select) select.innerHTML = "";
    return;
  }
  container.innerHTML = state.templates.map((tpl) => {
    const active = !state.templateIsNew && tpl.template_key === state.selectedTemplateKey;
    const badge = tpl.is_system ? '<span class="status-tag neutral-tag">Core</span>' : '<span class="status-tag demo-tag">Custom</span>';
    return `<button type="button" class="template-item${active ? " selected" : ""}" data-template-key="${escapeHtml(tpl.template_key)}">
      <div class="template-item-head"><strong>${escapeHtml(tpl.name)}</strong>${badge}</div>
      <small>${escapeHtml(tpl.description || tpl.body.slice(0, 65))}</small>
    </button>`;
  }).join("");

  if (select) {
    const previous = select.value;
    select.innerHTML = state.templates
      .map((tpl) => `<option value="${escapeHtml(tpl.template_key)}">${escapeHtml(tpl.name)}</option>`)
      .join("");
    if (previous && state.templates.some((tpl) => tpl.template_key === previous)) {
      select.value = previous;
    } else if (state.selectedTemplateKey && state.templates.some((tpl) => tpl.template_key === state.selectedTemplateKey)) {
      select.value = state.selectedTemplateKey;
    }
    syncBroadcastBodyFromSelectedTemplate();
  }
}

function renderTemplateButtonsEditor() {
  const container = $("#templateButtonsEditor");
  if (!container) return;
  const buttons = state.templateEditorButtons || [];
  if (!buttons.length) {
    container.innerHTML = '<p class="muted small-text" style="margin:0;">No interactive buttons attached to this template.</p>';
  } else {
    container.innerHTML = buttons.map((btn, index) => `
      <div class="btn-editor-row" data-btn-index="${index}">
        <input type="text" data-btn-field="id" maxlength="64" value="${escapeHtml(btn.id || "")}" placeholder="Button ID (e.g. schedule_checkup)" />
        <input type="text" data-btn-field="title" maxlength="40" value="${escapeHtml(btn.title || "")}" placeholder="Button label (e.g. 📅 Schedule)" />
        <button type="button" class="small-action" data-remove-btn="${index}">Remove</button>
      </div>
    `).join("");
  }
  const addBtn = $("#addTemplateButtonBtn");
  if (addBtn) addBtn.disabled = buttons.length >= 3;
}

function renderTemplateLivePreview() {
  const preview = $("#templateLivePreview");
  if (!preview) return;
  const body = $("#templateBodyInput")?.value || "";
  const rendered = escapeHtml(sampleRenderedText(body)).replace(/\n/g, "<br/>");
  const btns = (state.templateEditorButtons || [])
    .filter((b) => (b.title || "").trim())
    .map((b) => `<div class="wa-quick-btn" style="cursor:default;">${escapeHtml(b.title)}</div>`)
    .join("");
  preview.innerHTML = `${rendered || '<span class="muted">Enter message text above…</span>'}${btns ? `<div class="wa-quick-buttons">${btns}</div>` : ""}<small>Preview with sample customer data</small>`;
}

function selectTemplate(templateKey) {
  const tpl = state.templates.find((item) => item.template_key === templateKey);
  if (!tpl) return;
  state.templateIsNew = false;
  state.selectedTemplateKey = tpl.template_key;
  state.templateEditorButtons = (tpl.buttons || []).map((b) => ({ id: b.id, title: b.title }));
  $("#templateEditorEyebrow").textContent = tpl.is_system ? "CORE BOT TEMPLATE" : "CUSTOM BROADCAST TEMPLATE";
  $("#templateEditorHeading").textContent = tpl.name;
  $("#templateKeyInput").value = tpl.template_key;
  $("#templateNameInput").value = tpl.name || "";
  $("#templateDescInput").value = tpl.description || "";
  $("#templateBodyInput").value = tpl.body || "";
  $("#resetTemplateBtn")?.classList.toggle("hidden", !tpl.is_system);
  $("#deleteTemplateBtn")?.classList.toggle("hidden", Boolean(tpl.is_system));
  renderTemplateList();
  renderTemplateButtonsEditor();
  renderTemplateLivePreview();
}

function startNewTemplate() {
  state.templateIsNew = true;
  state.selectedTemplateKey = "";
  state.templateEditorButtons = [];
  $("#templateEditorEyebrow").textContent = "NEW CUSTOM TEMPLATE";
  $("#templateEditorHeading").textContent = "Create broadcast template";
  $("#templateKeyInput").value = "";
  $("#templateNameInput").value = "";
  $("#templateDescInput").value = "";
  $("#templateBodyInput").value = "Hi {customer_name}, ";
  $("#resetTemplateBtn")?.classList.add("hidden");
  $("#deleteTemplateBtn")?.classList.add("hidden");
  renderTemplateList();
  renderTemplateButtonsEditor();
  renderTemplateLivePreview();
  $("#templateNameInput")?.focus();
}

async function saveTemplate(event) {
  event.preventDefault();
  const submit = $("#saveTemplateBtn");
  submit.disabled = true;
  const payload = {
    name: $("#templateNameInput").value.trim(),
    description: $("#templateDescInput").value.trim(),
    body: $("#templateBodyInput").value.trim(),
    buttons: state.templateEditorButtons
      .map((b) => ({ id: (b.id || "").trim(), title: (b.title || "").trim() }))
      .filter((b) => b.id && b.title),
  };
  try {
    let saved;
    if (state.templateIsNew) {
      saved = await apiRequest(state.adminUrl, "/admin/templates", {
        method: "POST",
        body: JSON.stringify(payload),
      }, true);
      setToast("Custom template created.");
    } else {
      const key = $("#templateKeyInput").value;
      saved = await apiRequest(state.adminUrl, `/admin/templates/${encodeURIComponent(key)}`, {
        method: "PUT",
        body: JSON.stringify(payload),
      }, true);
      setToast("Template saved and active immediately.");
    }
    state.welcomeTemplate = null;
    await loadBroadcastsData();
    selectTemplate(saved.template_key);
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

async function resetActiveTemplate() {
  const key = $("#templateKeyInput").value;
  if (!key || state.templateIsNew) return;
  if (!window.confirm("Reset this built-in template back to its default text and buttons?")) return;
  try {
    const reset = await apiRequest(state.adminUrl, `/admin/templates/${encodeURIComponent(key)}/reset`, {
      method: "POST",
    }, true);
    state.welcomeTemplate = null;
    await loadBroadcastsData();
    selectTemplate(reset.template_key);
    setToast("Template reset to default.");
  } catch (error) {
    setToast(error.message, "error");
  }
}

async function deleteActiveTemplate() {
  const key = $("#templateKeyInput").value;
  if (!key || state.templateIsNew) return;
  if (!window.confirm("Delete this custom template?")) return;
  try {
    await apiRequest(state.adminUrl, `/admin/templates/${encodeURIComponent(key)}`, {
      method: "DELETE",
    }, true);
    state.selectedTemplateKey = "";
    await loadBroadcastsData();
    setToast("Template deleted.");
  } catch (error) {
    setToast(error.message, "error");
  }
}

function syncBroadcastBodyFromSelectedTemplate() {
  const key = $("#broadcastTemplateSelect")?.value;
  const tpl = state.templates.find((item) => item.template_key === key);
  const bodyEl = $("#broadcastCustomBody");
  if (tpl && bodyEl) {
    bodyEl.value = tpl.body || "";
  }
}

function matchedAudienceForSegment() {
  const segment = $("#broadcastSegmentSelect")?.value || "all";
  return state.broadcastAudience.filter((item) => {
    if (segment === "expiring_soon") return item.segments?.includes("expiring_soon");
    if (segment === "expired") return item.segments?.includes("expired");
    if (segment === "custom") return true;
    return true;
  });
}

function renderBroadcastAudience() {
  const container = $("#broadcastAudienceList");
  const countBadge = $("#broadcastMatchedCount");
  if (!container) return;
  if (!state.adminToken) {
    container.innerHTML = '<div class="empty-inline">Add the Admin API token in Settings to load recipients.</div>';
    if (countBadge) countBadge.textContent = "0 recipients";
    return;
  }
  const segment = $("#broadcastSegmentSelect")?.value || "all";
  const search = ($("#broadcastAudienceSearch")?.value || "").trim().toLowerCase();
  const segmentList = matchedAudienceForSegment();
  const visible = segmentList.filter((item) => {
    if (!search) return true;
    const hay = `${item.customer_name} ${item.phone_number} ${item.device_model}`.toLowerCase();
    return hay.includes(search);
  });

  const activeCount = segment === "custom"
    ? state.broadcastAudience.filter((item) => state.broadcastSelectedPhones.has(item.phone_number)).length
    : segmentList.length;
  if (countBadge) countBadge.textContent = `${activeCount} recipient${activeCount === 1 ? "" : "s"}`;

  if (!visible.length) {
    container.innerHTML = '<div class="empty-inline">No customers match this segment or filter.</div>';
    return;
  }
  container.innerHTML = visible.map((item) => {
    const checked = segment !== "custom" || state.broadcastSelectedPhones.has(item.phone_number);
    const disabled = segment !== "custom" ? "disabled" : "";
    const statusLabel = item.warranty_expires_at
      ? (item.days_remaining <= 0 ? `Expired (${item.expiry_display})` : `${item.days_remaining}d left (${item.expiry_display})`)
      : "CRM customer";
    return `<div class="audience-row">
      <label>
        <input type="checkbox" data-audience-phone="${escapeHtml(item.phone_number)}" ${checked ? "checked" : ""} ${disabled} />
        <span><strong>${escapeHtml(item.customer_name)}</strong> <small>${escapeHtml(item.phone_number)} · ${escapeHtml(item.device_model || "Laptop")}</small></span>
      </label>
      <small>${escapeHtml(statusLabel)}</small>
    </div>`;
  }).join("");
}

function renderBroadcastHistory() {
  const container = $("#broadcastHistoryList");
  if (!container) return;
  if (!state.broadcastHistory.length) {
    container.innerHTML = '<div class="empty-state">No broadcasts sent yet.</div>';
    return;
  }
  container.innerHTML = state.broadcastHistory.map((item) => {
    const when = item.created_at ? new Date(item.created_at).toLocaleString() : "";
    const stats = [
      item.simulator_delivered ? `${item.simulator_delivered} simulator` : "",
      item.whatsapp_sent ? `${item.whatsapp_sent} WhatsApp sent` : "",
      item.whatsapp_failed ? `${item.whatsapp_failed} failed` : "",
    ].filter(Boolean).join(" · ") || `${item.recipient_count} processed`;
    return `<article class="broadcast-history-item">
      <div class="broadcast-history-top">
        <strong>${escapeHtml(item.template_name)}</strong>
        <span class="status-tag neutral-tag">${escapeHtml(item.channel)}</span>
      </div>
      <div class="broadcast-history-meta">Segment: ${escapeHtml(item.segment)} · ${escapeHtml(stats)}</div>
      <div class="broadcast-history-meta">${escapeHtml(when)}</div>
    </article>`;
  }).join("");
}

async function sendBroadcast(event) {
  event.preventDefault();
  const templateKey = $("#broadcastTemplateSelect")?.value;
  const segment = $("#broadcastSegmentSelect")?.value || "all";
  const channel = $("#broadcastChannelSelect")?.value || "simulator";
  const customBody = ($("#broadcastCustomBody")?.value || "").trim();
  const phoneNumbers = segment === "custom" ? [...state.broadcastSelectedPhones] : [];
  if (!templateKey) {
    setToast("Choose a template first.", "error");
    return;
  }
  if (segment === "custom" && !phoneNumbers.length) {
    setToast("Select at least one customer recipient.", "error");
    return;
  }
  if ((channel === "whatsapp" || channel === "both") && !window.confirm("Send this broadcast via WhatsApp to the selected customers?")) {
    return;
  }
  const btn = $("#sendBroadcastBtn");
  btn.disabled = true;
  try {
    const result = await apiRequest(state.adminUrl, "/admin/broadcasts/send", {
      method: "POST",
      body: JSON.stringify({
        template_key: templateKey,
        segment,
        channel,
        phone_numbers: phoneNumbers,
        custom_body: customBody || null,
      }),
    }, true);
    setToast(`Broadcast delivered to ${result.recipient_count} recipient(s).`);
    await loadBroadcastsData();
  } catch (error) {
    setToast(error.message, "error");
  } finally {
    btn.disabled = false;
  }
}

async function loadBroadcastsData(showMessage = false) {
  if (!state.adminToken) {
    renderTemplateList();
    renderBroadcastAudience();
    renderBroadcastHistory();
    return;
  }
  try {
    const [templates, audienceResp, history] = await Promise.all([
      apiRequest(state.adminUrl, "/admin/templates", {}, true),
      apiRequest(state.adminUrl, "/admin/broadcasts/audience", {}, true),
      apiRequest(state.adminUrl, "/admin/broadcasts/history", {}, true),
    ]);
    state.templates = Array.isArray(templates) ? templates : [];
    state.broadcastAudience = audienceResp?.audience || [];
    state.broadcastHistory = Array.isArray(history) ? history : [];
    renderTemplateList();
    if (!state.templateIsNew) {
      const targetKey = state.templates.some((t) => t.template_key === state.selectedTemplateKey)
        ? state.selectedTemplateKey
        : (state.templates[0]?.template_key || "");
      if (targetKey) selectTemplate(targetKey);
    }
    renderBroadcastAudience();
    renderBroadcastHistory();
    if (showMessage) setToast("Templates & broadcast audience refreshed.");
  } catch (error) {
    if (showMessage) setToast(error.message, "error");
  }
}

document.addEventListener("click", (event) => {
  const tplBtn = event.target.closest("[data-template-key]");
  if (tplBtn) {
    selectTemplate(tplBtn.dataset.templateKey);
    return;
  }
  const insertBtn = event.target.closest("[data-insert-var]");
  if (insertBtn) {
    const textarea = $("#templateBodyInput");
    if (textarea) {
      const token = insertBtn.dataset.insertVar;
      const start = textarea.selectionStart ?? textarea.value.length;
      const end = textarea.selectionEnd ?? textarea.value.length;
      textarea.value = textarea.value.slice(0, start) + token + textarea.value.slice(end);
      textarea.focus();
      textarea.setSelectionRange(start + token.length, start + token.length);
      renderTemplateLivePreview();
    }
    return;
  }
  const removeBtn = event.target.closest("[data-remove-btn]");
  if (removeBtn) {
    const idx = Number(removeBtn.dataset.removeBtn);
    state.templateEditorButtons.splice(idx, 1);
    renderTemplateButtonsEditor();
    renderTemplateLivePreview();
  }
});

$("#addTemplateButtonBtn")?.addEventListener("click", () => {
  if (state.templateEditorButtons.length >= 3) return;
  const idx = state.templateEditorButtons.length + 1;
  state.templateEditorButtons.push({ id: `action_${idx}`, title: "Button" });
  renderTemplateButtonsEditor();
  renderTemplateLivePreview();
});
$("#templateButtonsEditor")?.addEventListener("input", (event) => {
  const row = event.target.closest("[data-btn-index]");
  if (!row) return;
  const idx = Number(row.dataset.btnIndex);
  const field = event.target.dataset.btnField;
  if (field && state.templateEditorButtons[idx]) {
    state.templateEditorButtons[idx][field] = event.target.value;
    renderTemplateLivePreview();
  }
});
$("#templateBodyInput")?.addEventListener("input", renderTemplateLivePreview);
$("#templateEditorForm")?.addEventListener("submit", saveTemplate);
$("#resetTemplateBtn")?.addEventListener("click", resetActiveTemplate);
$("#deleteTemplateBtn")?.addEventListener("click", deleteActiveTemplate);
$("#broadcastTemplateSelect")?.addEventListener("change", syncBroadcastBodyFromSelectedTemplate);
$("#broadcastSegmentSelect")?.addEventListener("change", renderBroadcastAudience);
$("#broadcastAudienceSearch")?.addEventListener("input", renderBroadcastAudience);
$("#broadcastAudienceList")?.addEventListener("change", (event) => {
  const phone = event.target.dataset.audiencePhone;
  if (!phone) return;
  if (event.target.checked) state.broadcastSelectedPhones.add(phone);
  else state.broadcastSelectedPhones.delete(phone);
  const countBadge = $("#broadcastMatchedCount");
  if (countBadge && $("#broadcastSegmentSelect")?.value === "custom") {
    countBadge.textContent = `${state.broadcastSelectedPhones.size} recipient${state.broadcastSelectedPhones.size === 1 ? "" : "s"}`;
  }
});
$("#broadcastSendForm")?.addEventListener("submit", sendBroadcast);

initializeEventHandlers();
renderSimulatorWelcome($("#simulatorMessages"));
renderClients();
refreshBusinessData();
loadAdminAppointments();
loadBroadcastsData();
