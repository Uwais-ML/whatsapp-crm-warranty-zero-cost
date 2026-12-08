const state = {
  warranties: [],
  nearExpiry: [],
  sentLogs: [],
  windowDays: 10,
  reminderDays: [10, 7, 4, 1],
  occasions: [],
  simulationDate: localStorage.getItem("repairWarrantySimulationDate") || todayInputValue(),
  simulationLog: [],
};

const $ = (selector, root = document) => root.querySelector(selector);

function todayInputValue() {
  const now = new Date();
  const localDate = new Date(now.getTime() - now.getTimezoneOffset() * 60000);
  return localDate.toISOString().slice(0, 10);
}

function escapeHtml(value = "") {
  return String(value).replace(/[&<>"']/g, (character) => ({
    "&": "&amp;",
    "<": "&lt;",
    ">": "&gt;",
    '"': "&quot;",
    "'": "&#39;",
  })[character]);
}

function showToast(message, type = "success") {
  const toast = document.createElement("div");
  toast.className = `toast${type === "error" ? " error" : ""}`;
  toast.textContent = message;
  $("#toastRegion").append(toast);
  window.setTimeout(() => toast.remove(), 4200);
}

async function adminRequest(path, options = {}) {
  const isLocalHost = ["localhost", "127.0.0.1"].includes(window.location.hostname);
  const saved = localStorage.getItem("repairAdminApiUrl");
  const base = (
    !isLocalHost && (!saved || /^https?:\/\/(localhost|127\.0\.0\.1)(:\d+)?(\/|$)/i.test(saved))
      ? window.location.origin
      : (saved || (isLocalHost && ["5173", "5174"].includes(window.location.port) ? "http://localhost:8001" : window.location.origin))
  ).replace(/\/+$/, "");
  const token = sessionStorage.getItem("repairAdminToken");
  if (!token) throw new Error("Add the admin API token in Settings before managing warranties.");
  const headers = new Headers(options.headers || {});
  headers.set("Authorization", `Bearer ${token}`);
  if (options.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  let response;
  try {
    response = await fetch(`${base}${path}`, { ...options, headers });
  } catch {
    throw new Error(`Could not reach ${base}. Check the admin API URL and server.`);
  }
  const body = await response.text();
  let result = null;
  if (body) {
    try {
      result = JSON.parse(body);
    } catch {
      result = body;
    }
  }
  if (!response.ok) {
    const detail = typeof result === "object" && result !== null ? result.detail : result;
    throw new Error(detail || `Request failed with status ${response.status}.`);
  }
  return result;
}

function dateDifferenceInDays(targetDate, currentDate) {
  const parseDate = (value) => {
    const [year, month, day] = String(value).slice(0, 10).split("-").map(Number);
    return Date.UTC(year, month - 1, day);
  };
  return Math.round((parseDate(targetDate) - parseDate(currentDate)) / 86400000);
}

function nextWarrantyMilestone(daysRemaining) {
  if (daysRemaining <= 0) return daysRemaining === 0 ? "Expires today" : "Expired";
  const next = state.reminderDays
    .filter((days) => days <= daysRemaining)
    .sort((left, right) => right - left)[0];
  if (next === undefined) return "No reminder scheduled";
  const wait = daysRemaining - next;
  return wait === 0 ? `Due today (${next}d)` : `In ${wait}d (${next}d before expiry)`;
}

function renderNearExpiryDashboard() {
  const body = $("#warrantyNearExpiryBody");
  const countEl = $("#warrantyNearExpiryCount");
  const winEl = $("#warrantyWindowDays");
  if (winEl) winEl.textContent = String(state.windowDays || 10);
  if (!body) return;
  if (!state.nearExpiry.length) {
    body.innerHTML = '<tr><td colspan="5" class="empty-inline">No CRM invoices are within the near-warranty window for this date.</td></tr>';
    if (countEl) countEl.textContent = "0";
    return;
  }
  if (countEl) countEl.textContent = String(state.nearExpiry.length);
  body.innerHTML = state.nearExpiry.map((item) => {
    const badge = item.already_sent
      ? `<span class="status-tag neutral-tag">Sent (${item.last_reminded_milestone}d)</span>`
      : item.is_milestone
        ? '<span class="status-tag demo-tag">Due today</span>'
        : '<span class="status-tag neutral-tag">Upcoming</span>';
    const invLabel = item.invoice_number ? ` · #${escapeHtml(item.invoice_number)}` : "";
    return `<tr>
      <td><strong>${escapeHtml(item.customer_name)}</strong><small>${escapeHtml(item.phone_number)}</small></td>
      <td>${escapeHtml(item.device_model)}${invLabel}</td>
      <td>${escapeHtml(item.warranty_expires_at)}</td>
      <td><span class="warranty-days warranty-days-soon">${item.days_remaining}d</span></td>
      <td>${badge}</td>
    </tr>`;
  }).join("");
}

function renderWarrantyRecords() {
  const body = $("#warrantyRecordsBody");
  if (!state.warranties.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty-inline">No CRM warranty records yet. Add a purchase with warranty in Customer CRM.</td></tr>';
    $("#warrantyRecordCount").textContent = "0";
    return;
  }
  $("#warrantyRecordCount").textContent = String(state.warranties.length);
  body.innerHTML = state.warranties.map((warranty) => {
    const daysRemaining = dateDifferenceInDays(
      warranty.warranty_expires_at,
      state.simulationDate,
    );
    const remainingLabel = daysRemaining < 0
      ? `${Math.abs(daysRemaining)}d overdue`
      : `${daysRemaining}d`;
    const invLabel = warranty.invoice_number ? `<small>#${escapeHtml(warranty.invoice_number)}</small>` : "";
    const lastSent = warranty.last_reminded_milestone !== null && warranty.last_reminded_milestone !== undefined
      ? `${warranty.last_reminded_milestone}d milestone`
      : "Not sent yet";
    return `<tr>
      <td><strong>${escapeHtml(warranty.customer_name)}</strong><small>${escapeHtml(warranty.phone_number)}</small></td>
      <td>${escapeHtml(warranty.device_model)}${invLabel}</td>
      <td>${escapeHtml(warranty.warranty_expires_at)}</td>
      <td><span class="warranty-days${daysRemaining <= 10 ? " warranty-days-soon" : ""}">${remainingLabel}</span></td>
      <td>${escapeHtml(nextWarrantyMilestone(daysRemaining))}</td>
      <td>${escapeHtml(lastSent)}</td>
    </tr>`;
  }).join("");
}

function renderSentWarrantyLogs() {
  const container = $("#warrantySentLogsList");
  const countEl = $("#warrantySentLogsCount");
  if (!container) return;
  if (countEl) countEl.textContent = String(state.sentLogs.length);
  if (!state.sentLogs.length) {
    container.innerHTML = '<div class="empty-state">No warranty messages recorded yet.</div>';
    return;
  }
  container.innerHTML = state.sentLogs.map((log) => {
    const when = log.sent_at ? new Date(log.sent_at).toLocaleString() : "";
    const btns = Array.isArray(log.buttons) && log.buttons.length
      ? `<div class="wa-quick-buttons" style="margin-top:6px;">${log.buttons.map((b) => `<span class="wa-quick-btn" style="cursor:default;">${escapeHtml(b.title || b.id || "")}</span>`).join("")}</div>`
      : "";
    return `<article class="warranty-message-preview">
      <div class="warranty-message-heading">
        <span><strong>${escapeHtml(log.customer_name)}</strong><small>${escapeHtml(log.phone_number)} · ${escapeHtml(log.device_model)}</small></span>
        <span class="status-tag neutral-tag">${escapeHtml(log.channel || "whatsapp")} · ${escapeHtml(String(log.days_remaining))}d</span>
      </div>
      <p>${escapeHtml(log.message)}</p>
      ${btns}
      <small class="warranty-not-sent">${escapeHtml(log.delivery_status)}${when ? ` · ${escapeHtml(when)}` : ""}</small>
    </article>`;
  }).join("");
}

function renderSimulationLog() {
  const container = $("#warrantySimulationLog");
  if (!state.simulationLog.length) {
    container.innerHTML = '<div class="empty-state">No simulated days yet. Preview a date or advance the calendar.</div>';
    return;
  }
  container.innerHTML = [...state.simulationLog]
    .sort((left, right) => left.date.localeCompare(right.date))
    .map((day) => {
      const eventContent = day.events.length
        ? day.events.map((item) => {
          const badge = item.occasion_name
            ? `${item.occasion_name} (${item.days_remaining}d)`
            : item.days_remaining === 0
              ? "Expires today (0d)"
              : item.days_remaining < 0
                ? `${Math.abs(item.days_remaining)}d after expiry`
                : `${item.days_remaining}d before expiry`;
          const btns = Array.isArray(item.buttons) && item.buttons.length
            ? `<div class="wa-quick-buttons" style="margin-top:6px;">${item.buttons.map((b) => `<span class="wa-quick-btn" style="cursor:default;">${escapeHtml(b.title)}</span>`).join("")}</div>`
            : "";
          return `
          <article class="warranty-message-preview">
            <div class="warranty-message-heading">
              <span><strong>${escapeHtml(item.customer_name)}</strong><small>${escapeHtml(item.phone_number)} · ${escapeHtml(item.device_model)}</small></span>
              <span class="status-tag demo-tag">${escapeHtml(badge)}</span>
            </div>
            <p>${escapeHtml(item.message)}</p>
            ${btns}
            <small class="warranty-not-sent">${escapeHtml(item.delivery_status)}</small>
            <button class="small-action" type="button" data-action="send-warranty-test" data-phone="${escapeHtml(item.phone_number)}" data-date="${escapeHtml(day.date)}">Send this preview via Twilio</button>
          </article>`;
        }).join("")
        : '<p class="muted small-text">No warranty reminders are due on this date.</p>';
      return `<section class="warranty-log-day">
        <div class="warranty-log-date"><strong>${escapeHtml(day.date)}</strong><span>${day.events.length} preview${day.events.length === 1 ? "" : "s"}</span></div>
        <div class="warranty-message-list">${eventContent}</div>
      </section>`;
    }).join("");
}

function renderWarrantyOccasions() {
  const container = $("#warrantyOccasionsList");
  if (!container) return;
  if (!state.occasions.length) {
    container.innerHTML = '<div class="empty-state">No occasions configured yet. Click + Add occasion to create one.</div>';
    return;
  }
  container.innerHTML = state.occasions.map((occ, idx) => `
    <div class="warranty-occasion-card" data-occ-idx="${idx}">
      <div class="warranty-occasion-top">
        <label class="field"><span>Occasion name</span><input type="text" data-occ-field="name" value="${escapeHtml(occ.name || "")}" placeholder="e.g. Early Renewal" /></label>
        <label class="field" style="max-width:150px;"><span>Days vs expiry</span><input type="number" min="-365" max="365" data-occ-field="days_offset" value="${escapeHtml(String(occ.days_offset ?? 0))}" title="Positive = before expiry, 0 = expiry day, Negative = after expiry" /></label>
        <label class="warranty-occasion-toggle"><input type="checkbox" data-occ-field="enabled" ${occ.enabled !== false ? "checked" : ""} /> <span>Active</span></label>
        <button class="text-button" type="button" data-occ-remove="${idx}" aria-label="Remove occasion">Remove</button>
      </div>
      <label class="field"><span>Custom message (optional — leave blank to use default template; placeholders: {customer_name}, {device_model}, {expiry}, {days_remaining})</span><textarea rows="2" data-occ-field="message_template" placeholder="Hi {customer_name}, your {device_model} expires on {expiry}...">${escapeHtml(occ.message_template || "")}</textarea></label>
    </div>
  `).join("");

  container.querySelectorAll("[data-occ-field]").forEach((el) => {
    const idx = Number(el.closest("[data-occ-idx]")?.dataset.occIdx);
    const field = el.dataset.occField;
    el.addEventListener("input", () => {
      if (!state.occasions[idx]) return;
      if (field === "enabled") state.occasions[idx].enabled = el.checked;
      else if (field === "days_offset") state.occasions[idx].days_offset = Number(el.value || 0);
      else state.occasions[idx][field] = el.value;
    });
    if (field === "enabled") {
      el.addEventListener("change", () => {
        if (state.occasions[idx]) state.occasions[idx].enabled = el.checked;
      });
    }
  });
  container.querySelectorAll("[data-occ-remove]").forEach((btn) => {
    btn.addEventListener("click", () => {
      const idx = Number(btn.dataset.occRemove);
      state.occasions.splice(idx, 1);
      renderWarrantyOccasions();
    });
  });
}

function renderWarrantyPortal() {
  $("#warrantySimulationDate").value = state.simulationDate;
  $("#warrantyReminderDays").value = state.reminderDays.join(", ");
  renderNearExpiryDashboard();
  renderWarrantyRecords();
  renderWarrantyOccasions();
  renderSentWarrantyLogs();
  renderSimulationLog();
}

async function loadWarrantyPortal(showMessage = false) {
  if (!sessionStorage.getItem("repairAdminToken")) {
    state.warranties = [];
    state.nearExpiry = [];
    state.sentLogs = [];
    $("#warrantyRecordsBody").innerHTML = '<tr><td colspan="6" class="empty-inline">Add the admin API token in Settings to view warranty records.</td></tr>';
    if ($("#warrantyNearExpiryBody")) {
      $("#warrantyNearExpiryBody").innerHTML = '<tr><td colspan="5" class="empty-inline">Add the admin API token in Settings to fetch near-warranty invoices.</td></tr>';
    }
    $("#warrantyRecordCount").textContent = "0";
    $("#warrantySimulationStatus").textContent = "Admin API token required to load CRM warranty records.";
    renderSentWarrantyLogs();
    renderSimulationLog();
    return;
  }
  try {
    const [warranties, dashboard, schedule, simDateResp] = await Promise.all([
      adminRequest("/admin/warranties"),
      adminRequest("/admin/warranties/dashboard"),
      adminRequest("/admin/warranties/schedule"),
      adminRequest("/admin/warranties/simulated-date"),
    ]);
    state.warranties = Array.isArray(warranties) ? warranties : [];
    state.nearExpiry = dashboard?.records || [];
    state.sentLogs = dashboard?.sent_logs || [];
    state.windowDays = dashboard?.window_days || 10;
    state.reminderDays = schedule.reminder_days;
    state.occasions = Array.isArray(dashboard?.occasions) ? dashboard.occasions : [];
    if (simDateResp?.simulation_date) {
      state.simulationDate = simDateResp.simulation_date;
      localStorage.setItem("repairWarrantySimulationDate", state.simulationDate);
    }
    renderWarrantyPortal();
    $("#warrantySimulationStatus").textContent =
      `CRM warranty overview synced. Schedule: ${state.reminderDays.join(", ")} days before expiry (9:00 AM daily cron active).`;
    if (showMessage) showToast("CRM warranty overview refreshed.");
  } catch (error) {
    $("#warrantyRecordsBody").innerHTML = `<tr><td colspan="6" class="empty-inline">Could not load warranty data: ${escapeHtml(error.message)}</td></tr>`;
    $("#warrantySimulationStatus").textContent = "Could not load the warranty overview.";
    if (showMessage) showToast(error.message, "error");
  }
}

async function saveReminderSchedule(event) {
  event.preventDefault();
  const values = $("#warrantyReminderDays").value
    .split(/[,\s;]+/)
    .filter(Boolean)
    .map(Number);
  if (!values.length || values.some((day) => !Number.isInteger(day) || day < 1 || day > 365)) {
    showToast("Enter whole reminder days between 1 and 365.", "error");
    return;
  }
  if (new Set(values).size !== values.length) {
    showToast("Each reminder day must be unique.", "error");
    return;
  }
  const submit = $('button[type="submit"]', event.currentTarget);
  submit.disabled = true;
  try {
    const result = await adminRequest("/admin/warranties/schedule", {
      method: "PUT",
      body: JSON.stringify({ reminder_days: values }),
    });
    state.reminderDays = result.reminder_days;
    await loadWarrantyPortal();
    $("#warrantySimulationStatus").textContent =
      `Reminder schedule saved: ${state.reminderDays.join(", ")} days before expiry.`;
    showToast("Reminder schedule saved.");
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

function addDaysToDate(dateValue, days) {
  const [year, month, day] = dateValue.split("-").map(Number);
  const next = new Date(Date.UTC(year, month - 1, day + days));
  return `${next.getUTCFullYear()}-${String(next.getUTCMonth() + 1).padStart(2, "0")}-${String(next.getUTCDate()).padStart(2, "0")}`;
}

async function previewWarrantyDay(simulationDate) {
  if (!simulationDate) {
    showToast("Choose a simulated date first.", "error");
    return;
  }
  try {
    const [result, delivery] = await Promise.all([
      adminRequest("/admin/warranties/simulate-day", {
        method: "POST",
        body: JSON.stringify({ simulation_date: simulationDate }),
      }),
      adminRequest("/admin/warranties/simulated-date", {
        method: "PUT",
        body: JSON.stringify({ simulation_date: simulationDate }),
      }),
    ]);
    state.simulationDate = result.simulation_date;
    state.nearExpiry = result.near_expiry || [];
    state.windowDays = result.window_days || state.windowDays;
    localStorage.setItem("repairWarrantySimulationDate", result.simulation_date);
    const previous = state.simulationLog.findIndex((day) => day.date === result.simulation_date);
    const day = {
      date: result.simulation_date,
      events: result.events.map((item) => ({
        ...item,
        delivery_status: "Delivered to Bot Simulator inbox",
      })),
    };
    if (previous >= 0) state.simulationLog[previous] = day;
    else state.simulationLog.push(day);

    const logs = await adminRequest("/admin/warranties/logs");
    state.sentLogs = Array.isArray(logs) ? logs : state.sentLogs;
    renderWarrantyPortal();
    window.dispatchEvent(new CustomEvent("app:simulator-updated", { detail: { warrantyPreview: true } }));

    const inboxCount = delivery?.delivered_to_inboxes ?? 0;
    $("#warrantySimulationStatus").textContent = result.events.length
      ? `Fetched ${state.nearExpiry.length} near-expiry invoice(s) on ${result.simulation_date}. ${result.events.length} due reminder(s) (${inboxCount} newly delivered to Bot Simulator).`
      : `Fetched ${state.nearExpiry.length} near-expiry invoice(s) on ${result.simulation_date}. No reminders due on this date.`;
  } catch (error) {
    showToast(error.message, "error");
  }
}

async function runDailyWarrantyCheck() {
  try {
    const res = await adminRequest("/admin/warranties/run-daily", { method: "POST" });
    await loadWarrantyPortal();
    showToast(`Daily check complete. WhatsApp reminders sent: ${res?.sent_count ?? 0}.`);
  } catch (error) {
    showToast(error.message, "error");
  }
}

function resetSimulation() {
  state.simulationDate = todayInputValue();
  state.simulationLog = [];
  localStorage.setItem("repairWarrantySimulationDate", state.simulationDate);
  loadWarrantyPortal();
  $("#warrantySimulationStatus").textContent = "Simulation reset to today. No real messages were sent.";
}

function initializeWarrantyLab() {
  $("#warrantySimulationDate").value = state.simulationDate;
  document.addEventListener("click", (event) => {
    const pageButton = event.target.closest('[data-page="warranties"]');
    if (pageButton) {
      window.setTimeout(() => {
        $("#pageCrumb").textContent = "Warranty lab";
      }, 0);
      loadWarrantyPortal();
    }
    const action = event.target.closest("[data-action]")?.dataset.action;
    if (action === "refresh-warranties") loadWarrantyPortal(true);
    if (action === "run-warranty-daily") runDailyWarrantyCheck();
    if (action === "simulate-warranty-day") {
      previewWarrantyDay($("#warrantySimulationDate").value);
    }
    if (action === "send-warranty-test") {
      const button = event.target.closest("button[data-phone][data-date]");
      if (!button) return;
      const phoneNumber = button.dataset.phone;
      const simulationDate = button.dataset.date;
      if (!window.confirm(`Send one real WhatsApp test message to ${phoneNumber}?`)) return;
      button.disabled = true;
      adminRequest("/admin/warranties/test-message", {
        method: "POST",
        body: JSON.stringify({
          phone_number: phoneNumber,
          simulation_date: simulationDate,
        }),
      }).then((result) => {
        button.textContent = "Test submitted to Twilio";
        const status = button.closest(".warranty-message-preview").querySelector(".warranty-not-sent");
        status.textContent = `Accepted by Twilio (${result.message_sid}); delivery may take a moment.`;
        loadWarrantyPortal();
        showToast("Twilio accepted the test message. Check WhatsApp for delivery.");
      }).catch((error) => {
        button.disabled = false;
        showToast(error.message, "error");
      });
    }
    if (action === "advance-warranty-day") {
      const currentDate = $("#warrantySimulationDate").value || state.simulationDate;
      previewWarrantyDay(addDaysToDate(currentDate, 1));
    }
    if (action === "reset-warranty-simulation") resetSimulation();
  });
async function saveWarrantyOccasions() {
  if (!state.occasions.length) {
    showToast("Add at least one occasion before saving.", "error");
    return;
  }
  const offsets = state.occasions.map((o) => Number(o.days_offset));
  if (offsets.some((d) => !Number.isInteger(d) || d < -365 || d > 365)) {
    showToast("Days vs expiry must be whole numbers between -365 and 365.", "error");
    return;
  }
  if (new Set(offsets).size !== offsets.length) {
    showToast("Each occasion must have a unique days offset.", "error");
    return;
  }
  const btn = $("#saveWarrantyOccasionsBtn");
  if (btn) btn.disabled = true;
  try {
    const payload = state.occasions.map((occ, idx) => ({
      id: occ.id || `occ_${occ.days_offset}d_${idx}`,
      name: String(occ.name || "").trim() || `Occasion (${occ.days_offset}d)`,
      days_offset: Number(occ.days_offset),
      message_template: String(occ.message_template || "").trim(),
      enabled: occ.enabled !== false,
    }));
    const result = await adminRequest("/admin/warranties/occasions", {
      method: "PUT",
      body: JSON.stringify({ occasions: payload }),
    });
    state.occasions = result.occasions || payload;
    state.reminderDays = result.reminder_days || state.reminderDays;
    await loadWarrantyPortal();
    showToast("Expiry occasions saved.");
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    if (btn) btn.disabled = false;
  }
}

  $("#warrantyScheduleForm").addEventListener("submit", saveReminderSchedule);
  $("#addWarrantyOccasionBtn")?.addEventListener("click", () => {
    state.occasions.push({
      id: `occ_custom_${Date.now()}`,
      name: "Custom Occasion",
      days_offset: 3,
      message_template: "Hi {customer_name}, reminder for your {device_model} (expires {expiry}).",
      enabled: true,
    });
    renderWarrantyOccasions();
  });
  $("#saveWarrantyOccasionsBtn")?.addEventListener("click", saveWarrantyOccasions);
  $("#settingsForm").addEventListener("submit", () => {
    window.setTimeout(() => {
      if ($('[data-view="warranties"]')?.classList.contains("active")) {
        loadWarrantyPortal();
      }
    }, 0);
  });
  $("#warrantySimulationDate").addEventListener("change", (event) => {
    state.simulationDate = event.currentTarget.value;
    localStorage.setItem("repairWarrantySimulationDate", state.simulationDate);
    renderWarrantyRecords();
    $("#warrantySimulationStatus").textContent =
      `Selected ${state.simulationDate}. Click 'Preview this day' to fetch near-expiry CRM invoices.`;
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeWarrantyLab, { once: true });
} else {
  initializeWarrantyLab();
}
