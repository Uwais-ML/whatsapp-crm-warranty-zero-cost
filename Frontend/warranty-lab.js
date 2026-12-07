const state = {
  warranties: [],
  reminderDays: [10, 7, 4, 1],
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
  const base = (localStorage.getItem("repairAdminApiUrl") || "http://localhost:8001")
    .replace(/\/+$/, "");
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

function renderWarrantyRecords() {
  const body = $("#warrantyRecordsBody");
  if (!state.warranties.length) {
    body.innerHTML = '<tr><td colspan="6" class="empty-inline">No warranty records yet. Add the first customer above.</td></tr>';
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
    return `<tr>
      <td><strong>${escapeHtml(warranty.customer_name)}</strong><small>${escapeHtml(warranty.phone_number)}</small></td>
      <td>${escapeHtml(warranty.device_model)}</td>
      <td>${escapeHtml(warranty.warranty_expires_at)}</td>
      <td><span class="warranty-days${daysRemaining <= 10 ? " warranty-days-soon" : ""}">${remainingLabel}</span></td>
      <td>${escapeHtml(nextWarrantyMilestone(daysRemaining))}</td>
      <td><button class="small-action" type="button" data-action="edit-warranty" data-phone="${escapeHtml(warranty.phone_number)}">Edit</button></td>
    </tr>`;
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
          const badge = item.days_remaining === 0
            ? "Expires today (0d)"
            : `${item.days_remaining}d before expiry`;
          const btns = Array.isArray(item.buttons) && item.buttons.length
            ? `<div style="display:flex;gap:6px;flex-wrap:wrap;margin-top:6px;">${item.buttons.map((b) => `<span class="status-tag neutral-tag">${escapeHtml(b.title)}</span>`).join("")}</div>`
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

function renderWarrantyPortal() {
  $("#warrantySimulationDate").value = state.simulationDate;
  $("#warrantyReminderDays").value = state.reminderDays.join(", ");
  renderWarrantyRecords();
  renderSimulationLog();
}

async function loadWarrantyPortal(showMessage = false) {
  if (!sessionStorage.getItem("repairAdminToken")) {
    state.warranties = [];
    $("#warrantyRecordsBody").innerHTML = '<tr><td colspan="6" class="empty-inline">Add the admin API token in Settings to manage warranty records.</td></tr>';
    $("#warrantyRecordCount").textContent = "0";
    $("#warrantySimulationStatus").textContent = "Admin API token required to load records or run a preview.";
    renderSimulationLog();
    return;
  }
  try {
    const [warranties, schedule, simDateResp] = await Promise.all([
      adminRequest("/admin/warranties"),
      adminRequest("/admin/warranties/schedule"),
      adminRequest("/admin/warranties/simulated-date"),
    ]);
    state.warranties = warranties;
    state.reminderDays = schedule.reminder_days;
    if (simDateResp?.simulation_date) {
      state.simulationDate = simDateResp.simulation_date;
      localStorage.setItem("repairWarrantySimulationDate", state.simulationDate);
    }
    renderWarrantyPortal();
    $("#warrantySimulationStatus").textContent =
      `Ready to preview. Schedule: ${state.reminderDays.join(", ")} days before expiry.`;
    if (showMessage) showToast("Warranty records refreshed.");
  } catch (error) {
    $("#warrantyRecordsBody").innerHTML = `<tr><td colspan="6" class="empty-inline">Could not load warranty data: ${escapeHtml(error.message)}</td></tr>`;
    $("#warrantySimulationStatus").textContent = "Could not load the warranty sandbox.";
    if (showMessage) showToast(error.message, "error");
  }
}

async function saveWarranty(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const submit = $('button[type="submit"]', form);
  const payload = Object.fromEntries(new FormData(form).entries());
  submit.disabled = true;
  try {
    await adminRequest("/admin/warranties", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    form.reset();
    $("#warrantyFormStatus").textContent = "Use the same phone number to update an existing record.";
    submit.textContent = "Save warranty";
    await loadWarrantyPortal();
    showToast("Warranty saved. Message previews remain sandbox-only.");
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    submit.disabled = false;
  }
}

function editWarranty(phoneNumber) {
  const warranty = state.warranties.find((item) => item.phone_number === phoneNumber);
  if (!warranty) return;
  const form = $("#warrantyForm");
  for (const [field, value] of Object.entries(warranty)) {
    const input = form.elements.namedItem(field);
    if (input) input.value = value || "";
  }
  $("#warrantyFormStatus").textContent = `Editing ${warranty.customer_name}. Save to update this record.`;
  $('button[type="submit"]', form).textContent = "Update warranty";
  form.scrollIntoView({ behavior: "smooth", block: "center" });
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
    renderWarrantyPortal();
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
    renderWarrantyPortal();
    const inboxCount = delivery?.delivered_to_inboxes ?? 0;
    $("#warrantySimulationStatus").textContent = result.events.length
      ? `System date set to ${result.simulation_date}. ${result.events.length} due reminder(s) (${inboxCount} newly delivered to Bot Simulator inboxes).`
      : `System date set to ${result.simulation_date}. No warranty reminders due on this date.`;
  } catch (error) {
    showToast(error.message, "error");
  }
}

function resetSimulation() {
  state.simulationDate = todayInputValue();
  state.simulationLog = [];
  localStorage.setItem("repairWarrantySimulationDate", state.simulationDate);
  renderWarrantyPortal();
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
    if (action === "edit-warranty") {
      editWarranty(event.target.closest("[data-phone]")?.dataset.phone || "");
    }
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
  $("#warrantyForm").addEventListener("submit", saveWarranty);
  $("#warrantyScheduleForm").addEventListener("submit", saveReminderSchedule);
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
      `Selected ${state.simulationDate}. Preview it or advance one day to see due reminders.`;
  });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initializeWarrantyLab, { once: true });
} else {
  initializeWarrantyLab();
}
