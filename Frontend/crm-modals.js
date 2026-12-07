import { adminFetch, downloadAdminCsv, escapeHtml, showToast } from "./crm-api.js";

function toggleModal(id, visible) {
  const modal = document.getElementById(id);
  if (!modal) return;
  modal.classList.toggle("hidden", !visible);
  if (visible) {
    window.setTimeout(() => modal.querySelector("input:not([type=hidden]), select, textarea")?.focus(), 30);
  }
}

function populateGstForm(form, data = {}) {
  if (!form || !data) return;
  const fields = [
    "customer_name", "phone", "deal_type", "invoice_number", "invoice_date",
    "item_or_device", "subtotal", "gst_amount", "total_amount", "warranty_months", "notes",
  ];
  for (const name of fields) {
    const input = form.elements.namedItem(name);
    if (input && data[name] != null) input.value = String(data[name]);
  }
}

async function runWithSubmitLock(form, task) {
  const submit = form.querySelector('button[type="submit"]');
  if (submit) submit.disabled = true;
  try {
    await task();
  } catch (error) {
    showToast(error.message, "error");
  } finally {
    if (submit) submit.disabled = false;
  }
}

export function setupCrmModals({ onRefresh }) {
  const bulkForm = document.getElementById("crmBulkImportForm");
  const bulkResult = document.getElementById("crmBulkImportResult");
  const gstForm = document.getElementById("crmGstPdfConfirmForm");
  const gstFileInput = document.getElementById("crmGstPdfFileInput");
  const tagRulesForm = document.getElementById("crmTagRulesForm");
  const addCustForm = document.getElementById("crmAddCustomerForm");
  const modalIds = ["crmBulkImportModal", "crmGstPdfModal", "crmTagRulesModal", "crmAddCustomerModal"];

  document.addEventListener("click", (event) => {
    const closeBtn = event.target.closest("[data-crm-close]");
    if (closeBtn) toggleModal(closeBtn.dataset.crmClose, false);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") modalIds.forEach((id) => toggleModal(id, false));
  });

  document.getElementById("crmDownloadTemplateBtn")?.addEventListener("click", async () => {
    try {
      await downloadAdminCsv("/admin/crm/import-template", "vyapar_crm_template.csv");
      showToast("Sample CSV template downloaded.");
    } catch (error) {
      showToast(error.message, "error");
    }
  });

  bulkForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    const file = document.getElementById("crmBulkFileInput")?.files?.[0];
    if (!file) return showToast("Select a .xlsx or .csv file first.", "error");
    runWithSubmitLock(bulkForm, async () => {
      const body = new FormData();
      body.append("file", file);
      const res = await adminFetch("/admin/crm/import-bulk", { method: "POST", body });
      if (bulkResult) {
        const count = res.rows_processed ?? res.imported ?? 0;
        bulkResult.innerHTML = `Imported <strong>${escapeHtml(String(count))}</strong> row(s) successfully.`;
      }
      showToast("Bulk Vyapar import completed.");
      bulkForm.reset();
      await onRefresh();
    });
  });

  document.getElementById("crmParseGstPdfBtn")?.addEventListener("click", async () => {
    const file = gstFileInput?.files?.[0];
    if (!file) return showToast("Choose a Vyapar GST PDF first.", "error");
    try {
      const body = new FormData();
      body.append("file", file);
      populateGstForm(gstForm, await adminFetch("/admin/crm/gst-pdf/parse", { method: "POST", body }));
      showToast("GST PDF parsed. Review fields and confirm.");
    } catch (error) {
      showToast(error.message, "error");
    }
  });

  const loadSample = async (kind) => {
    try {
      populateGstForm(gstForm, await adminFetch(`/admin/crm/gst-pdf/sample?kind=${encodeURIComponent(kind)}`));
      showToast(`Loaded demo ${kind} GST invoice.`);
    } catch (error) {
      showToast(error.message, "error");
    }
  };
  document.getElementById("crmSampleSalePdfBtn")?.addEventListener("click", () => loadSample("sale"));
  document.getElementById("crmSampleRepairPdfBtn")?.addEventListener("click", () => loadSample("repair"));

  gstForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    const raw = Object.fromEntries(new FormData(gstForm).entries());
    const payload = {
      customer_name: raw.customer_name.trim(),
      phone: raw.phone.trim(),
      deal_type: raw.deal_type || "sale",
      invoice_number: raw.invoice_number?.trim() || "",
      invoice_date: raw.invoice_date || null,
      item_or_device: raw.item_or_device.trim(),
      subtotal: Number(raw.subtotal || 0),
      gst_amount: Number(raw.gst_amount || 0),
      total_amount: Number(raw.total_amount || 0),
      warranty_months: Number(raw.warranty_months || 0),
      notes: raw.notes?.trim() || "",
      send_whatsapp: Boolean(gstForm.elements.namedItem("send_whatsapp")?.checked),
    };
    runWithSubmitLock(gstForm, async () => {
      const res = await adminFetch("/admin/crm/gst-pdf/confirm", { method: "POST", body: JSON.stringify(payload) });
      toggleModal("crmGstPdfModal", false);
      showToast("GST invoice saved to CRM.");
      if (payload.send_whatsapp) {
        window.dispatchEvent(new CustomEvent("app:simulator-updated", { detail: { customerId: res?.customer_id } }));
      }
      await onRefresh(res?.customer_id || null);
    });
  });

  tagRulesForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    const raw = Object.fromEntries(new FormData(tagRulesForm).entries());
    runWithSubmitLock(tagRulesForm, async () => {
      await adminFetch("/admin/crm/settings", {
        method: "PUT",
        body: JSON.stringify({
          repeated_min_closed: Number(raw.repeated_min_closed),
          high_value_repair_min: Number(raw.high_value_repair_min),
          high_value_buy_min: Number(raw.high_value_buy_min),
        }),
      });
      toggleModal("crmTagRulesModal", false);
      showToast("Tag rules updated.");
      await onRefresh();
    });
  });

  addCustForm?.addEventListener("submit", (event) => {
    event.preventDefault();
    const raw = Object.fromEntries(new FormData(addCustForm).entries());
    const payload = { phone: raw.phone.trim() };
    if (raw.customer_name?.trim()) payload.customer_name = raw.customer_name.trim();
    runWithSubmitLock(addCustForm, async () => {
      const created = await adminFetch("/admin/customers", { method: "POST", body: JSON.stringify(payload) });
      addCustForm.reset();
      toggleModal("crmAddCustomerModal", false);
      showToast("Customer saved.");
      await onRefresh(created?.id || null);
    });
  });

  return {
    openBulkImport: () => { if (bulkResult) bulkResult.textContent = ""; toggleModal("crmBulkImportModal", true); },
    openGstPdf: (prefill = null) => { gstForm?.reset(); if (gstFileInput) gstFileInput.value = ""; populateGstForm(gstForm, prefill); toggleModal("crmGstPdfModal", true); },
    openTagRules: async () => {
      toggleModal("crmTagRulesModal", true);
      try {
        const s = await adminFetch("/admin/crm/settings");
        if (tagRulesForm && s) {
          tagRulesForm.elements.namedItem("repeated_min_closed").value = s.repeated_min_closed ?? 2;
          tagRulesForm.elements.namedItem("high_value_repair_min").value = s.high_value_repair_min ?? 5000;
          tagRulesForm.elements.namedItem("high_value_buy_min").value = s.high_value_buy_min ?? 30000;
        }
      } catch (error) { showToast(error.message, "error"); }
    },
    openAddCustomer: () => { addCustForm?.reset(); toggleModal("crmAddCustomerModal", true); },
  };
}
