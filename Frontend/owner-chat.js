import { adminFetch, escapeHtml, formatPhoneDisplay, formatTimeShort, getApiConfig, initialsFor, showToast } from "./crm-api.js";

function senderMeta(msg) {
  const sender = String(msg.sender || "").toLowerCase();
  if (sender === "owner") return { cls: "from-owner", label: "Shop Owner" };
  if (msg.role === "user" || sender === "customer") return { cls: "from-customer", label: "Customer" };
  return { cls: "from-bot", label: "AI Bot" };
}

function renderThreadRow(t, selectedCid) {
  const name = t.customer_name || formatPhoneDisplay(t.phone) || "Guest";
  const badge = t.bot_auto_reply === false
    ? '<span class="crm-pill crm-pill-stage-lead">Bot Paused</span>'
    : '<span class="crm-pill crm-pill-wa">Bot Active</span>';
  return `<button type="button" class="owner-thread-card${t.conversation_id === selectedCid ? " selected" : ""}" data-owner-cid="${escapeHtml(t.conversation_id)}">
    <span class="avatar">${escapeHtml(initialsFor(name))}</span>
    <span class="owner-thread-copy">
      <span class="owner-thread-top"><strong>${escapeHtml(name)}</strong><time>${escapeHtml(formatTimeShort(t.updated_at))}</time></span>
      <span class="owner-thread-snippet">${escapeHtml(t.last_message || "No messages yet")}</span>
      <span class="owner-thread-meta"><span>${escapeHtml(formatPhoneDisplay(t.phone))}</span>${badge}</span>
    </span>
  </button>`;
}

function initOwnerChat() {
  const state = { threads: [], selectedCid: "", activeThread: null, search: "", filter: "all", lastSignature: "", pendingOpen: null, loadSeq: 0 };
  const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("expert_it_chat_sync") : null;
  const listEl = document.getElementById("ownerChatThreadList");
  const headerEl = document.getElementById("ownerChatHeader");
  const msgsEl = document.getElementById("ownerChatMessages");

  function renderThreads() {
    if (!listEl) return;
    if (!getApiConfig().adminToken) {
      listEl.innerHTML = '<div class="empty-inline">Add the Admin API token in Settings to load live inbox threads.</div>';
      return;
    }
    const q = state.search.trim().toLowerCase();
    const filtered = state.threads.filter((t) => {
      if (state.filter === "paused" && t.bot_auto_reply !== false) return false;
      if (state.filter === "active" && t.bot_auto_reply === false) return false;
      return !q || `${t.customer_name || ""} ${t.phone || ""} ${t.last_message || ""}`.toLowerCase().includes(q);
    });
    listEl.innerHTML = filtered.length
      ? filtered.map((t) => renderThreadRow(t, state.selectedCid)).join("")
      : '<div class="empty-inline">No matching conversations.</div>';
  }

  function renderActiveChat() {
    const t = state.activeThread;
    if (!headerEl || !msgsEl) return;
    if (!t) {
      headerEl.innerHTML = '<div class="owner-chat-customer"><span class="avatar avatar-bot">?</span><div><strong>Select a conversation</strong><small>Choose a customer thread on the left</small></div></div>';
      msgsEl.innerHTML = '<div class="empty-state" style="margin:auto;background:rgba(255,255,255,.88);">Select a customer thread to view messages and reply.</div>';
      return;
    }
    const name = t.customer_name || formatPhoneDisplay(t.phone) || "Customer";
    const deviceModel = t.device_model || t.customer_profile?.device_model || "";
    const paused = t.bot_auto_reply === false;
    headerEl.innerHTML = `
      <div class="owner-chat-customer">
        <span class="avatar">${escapeHtml(initialsFor(name))}</span>
        <div><strong>${escapeHtml(name)}</strong><small>${escapeHtml(formatPhoneDisplay(t.phone))}${deviceModel ? ` · ${escapeHtml(deviceModel)}` : ""}</small></div>
      </div>
      <div class="owner-chat-controls">
        <button type="button" class="bot-toggle-btn${paused ? " paused" : ""}" data-owner-toggle-bot="1">
          ${paused ? "⏸ Bot Paused (Owner Takeover)" : "● Bot Auto-Reply ON"}
        </button>
        <button type="button" class="button button-secondary button-small" data-owner-view-crm="1">View in CRM</button>
      </div>`;
    const messages = t.messages || [];
    msgsEl.innerHTML = messages.length ? messages.map((msg) => {
      const meta = senderMeta(msg);
      const btns = Array.isArray(msg.buttons) && msg.buttons.length
        ? `<div class="wa-quick-buttons">${msg.buttons.map((b) => `<span class="wa-quick-btn" style="cursor:default;">${escapeHtml(b.title || b.id || "")}</span>`).join("")}</div>`
        : "";
      return `<div class="owner-msg-bubble ${meta.cls}"><span class="owner-msg-sender">${meta.label}</span><span>${escapeHtml(msg.content || "")}</span>${btns}<time>${escapeHtml(formatTimeShort(msg.timestamp))}</time></div>`;
    }).join("") : '<div class="empty-state" style="margin:auto;background:rgba(255,255,255,.88);">No messages in this thread yet.</div>';
    msgsEl.scrollTop = msgsEl.scrollHeight;
  }

  async function loadThread(cid, silent = false) {
    if (!cid || !getApiConfig().adminToken) return;
    try {
      const thread = await adminFetch(`/admin/owner-chat/threads/${encodeURIComponent(cid)}`);
      const sig = `${thread.updated_at || ""}:${(thread.messages || []).length}:${thread.bot_auto_reply}`;
      if (silent && sig === state.lastSignature) return;
      state.lastSignature = sig;
      state.activeThread = thread;
      renderActiveChat();
    } catch (error) { if (!silent) showToast(error.message, "error"); }
  }

  async function loadThreads(silent = false) {
    const seq = ++state.loadSeq;
    if (!getApiConfig().adminToken) return renderThreads();
    try {
      const res = await adminFetch("/admin/owner-chat/threads");
      if (seq !== state.loadSeq) return;
      state.threads = Array.isArray(res) ? res : (res?.threads || []);
      if (state.pendingOpen) {
        const { conversationId, customerId, phone } = state.pendingOpen;
        const clean = String(phone || "").replace(/\D/g, "").slice(-10);
        const match = state.threads.find((t) =>
          (conversationId && t.conversation_id === conversationId)
          || (customerId && Number(t.customer_id) === Number(customerId))
          || (clean && String(t.phone || "").replace(/\D/g, "").endsWith(clean))
        );
        state.selectedCid = match?.conversation_id || conversationId || state.threads[0]?.conversation_id || "";
        state.pendingOpen = null;
      } else if (!state.selectedCid || !state.threads.some((t) => t.conversation_id === state.selectedCid)) {
        state.selectedCid = state.threads[0]?.conversation_id || "";
      }
      renderThreads();
      if (state.selectedCid) await loadThread(state.selectedCid, silent);
    } catch (error) { if (!silent) showToast(error.message, "error"); }
  }

  document.addEventListener("click", async (event) => {
    const threadBtn = event.target.closest("[data-owner-cid]");
    if (threadBtn) {
      state.selectedCid = threadBtn.dataset.ownerCid; state.lastSignature = "";
      renderThreads(); return loadThread(state.selectedCid);
    }
    const filterBtn = event.target.closest("[data-owner-filter]");
    if (filterBtn) {
      state.filter = filterBtn.dataset.ownerFilter;
      document.querySelectorAll("[data-owner-filter]").forEach((b) => b.classList.toggle("selected", b === filterBtn));
      return renderThreads();
    }
    if (event.target.closest("[data-owner-toggle-bot]") && state.activeThread) {
      const nextVal = state.activeThread.bot_auto_reply === false;
      try {
        await adminFetch(`/admin/owner-chat/threads/${encodeURIComponent(state.selectedCid)}/auto-reply`, {
          method: "PUT", body: JSON.stringify({ bot_auto_reply: nextVal }),
        });
        state.lastSignature = "";
        await loadThreads();
        channel?.postMessage({ type: "thread_updated", conversation_id: state.selectedCid, bot_auto_reply: nextVal });
        window.dispatchEvent(new CustomEvent("app:simulator-updated", { detail: { conversationId: state.selectedCid } }));
        showToast(nextVal ? "Bot auto-reply resumed." : "Bot paused — Owner takeover active.");
      } catch (error) { showToast(error.message, "error"); }
      return;
    }
    if (event.target.closest("[data-owner-view-crm]") && state.activeThread) {
      window.dispatchEvent(new CustomEvent("app:open-crm-customer", {
        detail: { customerId: state.activeThread.customer_id, phone: state.activeThread.phone },
      }));
    }
  });

  document.getElementById("ownerChatSearch")?.addEventListener("input", (event) => { state.search = event.currentTarget.value; renderThreads(); });
  document.getElementById("ownerChatRefreshBtn")?.addEventListener("click", () => loadThreads(false));
  document.getElementById("ownerChatComposeForm")?.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (!state.selectedCid) return showToast("Select a conversation first.", "error");
    const input = document.getElementById("ownerChatInput");
    const text = input?.value.trim();
    if (!text) return;
    const sendWhatsapp = Boolean(document.getElementById("ownerSendWhatsappCheck")?.checked);
    try {
      await adminFetch(`/admin/owner-chat/threads/${encodeURIComponent(state.selectedCid)}/messages`, {
        method: "POST", body: JSON.stringify({ message: text, content: text, send_whatsapp: sendWhatsapp }),
      });
      input.value = ""; state.lastSignature = "";
      await loadThreads();
      channel?.postMessage({ type: "thread_updated", conversation_id: state.selectedCid });
    } catch (error) { showToast(error.message, "error"); }
  });

  window.addEventListener("app:page-change", (event) => { if (event.detail?.page === "owner-chat") loadThreads(false); });
  window.addEventListener("app:open-owner-chat", (event) => { state.pendingOpen = event.detail || null; loadThreads(false); });
  channel?.addEventListener("message", (event) => {
    if (document.querySelector('[data-view="owner-chat"]')?.classList.contains("active") && event.data?.type) loadThreads(true);
  });
  window.setInterval(() => {
    if (document.querySelector('[data-view="owner-chat"]')?.classList.contains("active") && getApiConfig().adminToken) loadThreads(true);
  }, 2000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initOwnerChat, { once: true });
} else {
  initOwnerChat();
}
