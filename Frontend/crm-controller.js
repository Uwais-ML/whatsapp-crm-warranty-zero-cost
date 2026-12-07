import { adminFetch, getApiConfig, showToast } from "./crm-api.js";
import { renderDirectory } from "./crm-directory.js";
import { setupCrmModals } from "./crm-modals.js";
import { renderProfile } from "./crm-profile.js";

function resolveCustomerId(customers, pendingSelect, preferredId, currentId) {
  if (pendingSelect) {
    const clean = String(pendingSelect.phone || "").replace(/\D/g, "").slice(-10);
    const match = customers.find((c) =>
      (pendingSelect.customerId && Number(c.id) === Number(pendingSelect.customerId))
      || (clean && String(c.phone || "").replace(/\D/g, "").endsWith(clean))
    );
    if (match) return match.id;
  }
  if (preferredId && customers.some((c) => Number(c.id) === Number(preferredId))) return Number(preferredId);
  if (customers.some((c) => c.id === currentId)) return currentId;
  return customers[0]?.id ?? null;
}

function initCrmController() {
  const state = {
    customers: [], selectedId: null, profile: null, search: "", filter: "all",
    activeTab: "purchases", tagEditor: { open: false, tagKey: "", label: "", color: "blue" }, pendingSelect: null, loadSeq: 0,
  };
  const els = {
    list: document.getElementById("crmClientList"),
    count: document.getElementById("crmDirectoryCount"),
    filters: document.getElementById("crmFilterChips"),
    search: document.getElementById("crmSearchInput"),
    profile: document.getElementById("crmProfilePanel"),
  };

  const drawDir = () => renderDirectory({
    customers: state.customers, selectedId: state.selectedId, search: state.search,
    filter: state.filter, listEl: els.list, countEl: els.count, filterContainer: els.filters,
  });
  const drawProfile = () => renderProfile({
    profile: state.profile, activeTab: state.activeTab, tagEditor: state.tagEditor,
    containerEl: els.profile, hasToken: Boolean(getApiConfig().adminToken),
  });

  async function loadProfile(customerId) {
    if (!customerId || !getApiConfig().adminToken) { state.profile = null; return drawProfile(); }
    try {
      state.profile = await adminFetch(`/admin/crm/customers/${customerId}`);
      drawProfile();
    } catch (error) { showToast(error.message, "error"); }
  }

  async function loadDirectory(preferredId = null, showMessage = false) {
    const seq = ++state.loadSeq;
    if (!getApiConfig().adminToken) {
      state.customers = []; state.selectedId = null; state.profile = null;
      drawDir(); return drawProfile();
    }
    try {
      const res = await adminFetch("/admin/crm/customers");
      if (seq !== state.loadSeq) return;
      state.customers = Array.isArray(res) ? res : (res?.customers || []);
      state.selectedId = resolveCustomerId(state.customers, state.pendingSelect, preferredId, state.selectedId);
      state.pendingSelect = null;
      drawDir();
      await loadProfile(state.selectedId);
      if (showMessage) showToast("CRM records refreshed.");
    } catch (error) {
      if (seq !== state.loadSeq) return;
      if (els.list) els.list.innerHTML = '<div class="empty-inline">Could not load CRM customers.</div>';
      if (showMessage) showToast(error.message, "error");
    }
  }

  const modals = setupCrmModals({ onRefresh: (id) => loadDirectory(id || state.selectedId) });

  document.addEventListener("click", async (event) => {
    const action = event.target.closest("[data-crm-action]")?.dataset.crmAction;
    if (action) {
      const map = {
        "open-bulk-import": () => modals.openBulkImport(),
        "open-gst-pdf": () => modals.openGstPdf(),
        "open-tag-rules": () => modals.openTagRules(),
        "open-add-customer": () => modals.openAddCustomer(),
        "refresh-crm": () => loadDirectory(state.selectedId, true),
      };
      return map[action]?.();
    }
    const filterBtn = event.target.closest("[data-crm-filter]");
    if (filterBtn) { state.filter = filterBtn.dataset.crmFilter; return drawDir(); }

    const cardBtn = event.target.closest("[data-crm-customer-id]");
    if (cardBtn) {
      state.selectedId = Number(cardBtn.dataset.crmCustomerId);
      state.tagEditor = { open: false, tagKey: "", label: "", color: "blue" };
      drawDir(); return loadProfile(state.selectedId);
    }
    const tabBtn = event.target.closest("[data-crm-tab]");
    if (tabBtn) { state.activeTab = tabBtn.dataset.crmTab; return drawProfile(); }

    const profAct = event.target.closest("[data-crm-profile-action]")?.dataset.crmProfileAction;
    if (profAct === "open-chat" && state.profile) {
      return window.dispatchEvent(new CustomEvent("app:open-owner-chat", {
        detail: {
          customerId: state.profile.id, conversationId: state.profile.conversation_id || "",
          phone: state.profile.phone, customerName: state.profile.customer_name,
        },
      }));
    }
    if (profAct === "attach-gst" && state.profile) {
      return modals.openGstPdf({ customer_name: state.profile.customer_name || "", phone: state.profile.phone || "" });
    }
    if (event.target.closest("[data-crm-tag-add]")) {
      state.tagEditor = { open: true, tagKey: "", label: "", color: "blue" }; return drawProfile();
    }
    const editTag = event.target.closest("[data-crm-tag-edit]");
    if (editTag) {
      state.tagEditor = { open: true, tagKey: editTag.dataset.crmTagEdit, label: editTag.dataset.tagLabel || "", color: editTag.dataset.tagColor || "blue" };
      return drawProfile();
    }
    const delTag = event.target.closest("[data-crm-tag-delete]");
    if (delTag && state.selectedId) {
      try {
        await adminFetch(`/admin/crm/customers/${state.selectedId}/tags/${encodeURIComponent(delTag.dataset.crmTagDelete)}`, { method: "DELETE" });
        await loadDirectory(state.selectedId);
      } catch (error) { showToast(error.message, "error"); }
      return;
    }
    const colorDot = event.target.closest("[data-crm-pick-color]");
    if (colorDot) { state.tagEditor.color = colorDot.dataset.crmPickColor; return drawProfile(); }
    if (event.target.closest("[data-crm-tag-cancel]")) { state.tagEditor.open = false; return drawProfile(); }
  });

  els.search?.addEventListener("input", (event) => { state.search = event.currentTarget.value; drawDir(); });
  document.addEventListener("input", (event) => {
    if (event.target.name === "custom_color" && event.target.closest("#crmTagEditorForm")) {
      state.tagEditor.color = event.target.value;
      document.querySelectorAll(".crm-color-dot.active").forEach((d) => d.classList.remove("active"));
    }
  });

  document.addEventListener("submit", async (event) => {
    if (event.target.id === "crmTagEditorForm" && state.selectedId) {
      event.preventDefault();
      const form = event.target;
      const label = form.elements.namedItem("label").value.trim();
      const tagKey = form.elements.namedItem("tag_key").value.trim();
      const color = state.tagEditor.color || form.elements.namedItem("custom_color")?.value || "blue";
      try {
        const path = tagKey ? `/admin/crm/customers/${state.selectedId}/tags/${encodeURIComponent(tagKey)}` : `/admin/crm/customers/${state.selectedId}/tags`;
        await adminFetch(path, { method: tagKey ? "PUT" : "POST", body: JSON.stringify({ label, color }) });
        state.tagEditor.open = false;
        await loadDirectory(state.selectedId);
      } catch (error) { showToast(error.message, "error"); }
      return;
    }
    const inlineForm = event.target.closest("[data-crm-inline-form]");
    if (inlineForm && state.selectedId) {
      event.preventDefault();
      const endpointMap = { invoice: "invoices", repair: "repairs", visit: "visits", referral: "referrals" };
      const raw = Object.fromEntries(new FormData(inlineForm).entries());
      ["total_amount", "amount", "warranty_months"].forEach((k) => { if (raw[k] !== undefined) raw[k] = Number(raw[k] || 0); });
      if (raw.warranty_expires_at === "") delete raw.warranty_expires_at;
      try {
        await adminFetch(`/admin/crm/customers/${state.selectedId}/${endpointMap[inlineForm.dataset.crmInlineForm]}`, {
          method: "POST", body: JSON.stringify(raw),
        });
        showToast("Record saved.");
        await loadDirectory(state.selectedId);
      } catch (error) { showToast(error.message, "error"); }
    }
  });

  window.addEventListener("app:page-change", (event) => { if (event.detail?.page === "crm") loadDirectory(state.selectedId); });
  window.addEventListener("app:refresh-crm", (event) => loadDirectory(state.selectedId, Boolean(event.detail?.showMessage)));
  window.addEventListener("app:open-crm-customer", (event) => { state.pendingSelect = event.detail || null; loadDirectory(); });
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initCrmController, { once: true });
} else {
  initCrmController();
}
