import { escapeHtml, formatDateShort, formatInr, formatPhoneDisplay, initialsFor } from "./crm-api.js";

function stageBadge(prefix, stage) {
  const val = String(stage || "none").toLowerCase();
  if (!val || val === "none") return `<span class="crm-pill crm-pill-neutral">${escapeHtml(prefix)}: None</span>`;
  return `<span class="crm-pill crm-pill-stage-${escapeHtml(val)}">${escapeHtml(prefix)}: ${escapeHtml(val.charAt(0).toUpperCase() + val.slice(1))}</span>`;
}

function tagChipHtml(tag) {
  const color = String(tag.color || "slate").toLowerCase();
  const isHex = color.startsWith("#");
  const allowed = new Set(["purple", "amber", "blue", "green", "rose", "slate"]);
  const cls = isHex ? "crm-tag-chip" : `crm-tag-chip crm-tag-${allowed.has(color) ? color : "slate"}`;
  const style = isHex ? `style="background:${escapeHtml(color)}18;color:${escapeHtml(color)};border-color:${escapeHtml(color)}44;"` : "";
  const key = escapeHtml(tag.tag_key || tag.label);
  return `<span class="${cls}" ${style}>
    <button type="button" data-crm-tag-edit="${key}" data-tag-label="${escapeHtml(tag.label)}" data-tag-color="${escapeHtml(color)}" title="Edit tag">${escapeHtml(tag.label)}</button>
    <button type="button" data-crm-tag-delete="${key}" aria-label="Remove tag">×</button>
  </span>`;
}

function tagEditorHtml(tagEditor) {
  if (!tagEditor?.open) return "";
  const colors = [
    ["purple", "#7456c8"], ["amber", "#bd7d1b"], ["blue", "#2f65d9"],
    ["green", "#15966a"], ["rose", "#c84664"], ["slate", "#64748b"],
  ];
  const current = String(tagEditor.color || "blue");
  const hexVal = current.startsWith("#") ? current : (colors.find(([n]) => n === current)?.[1] || "#2f65d9");
  return `<form id="crmTagEditorForm" class="crm-tag-editor">
    <input type="hidden" name="tag_key" value="${escapeHtml(tagEditor.tagKey || "")}" />
    <input type="text" name="label" maxlength="40" required placeholder="Tag name (e.g. VIP)" value="${escapeHtml(tagEditor.label || "")}" />
    <div class="crm-color-dots">
      ${colors.map(([name, hex]) => `<button type="button" class="crm-color-dot${current === name ? " active" : ""}" style="background:${hex};" data-crm-pick-color="${name}" title="${name}"></button>`).join("")}
      <input type="color" name="custom_color" value="${escapeHtml(hexVal)}" title="Custom color" style="width:24px;height:22px;padding:0;border:0;background:transparent;" />
    </div>
    <button class="button button-primary button-small" type="submit">Save</button>
    <button class="button button-secondary button-small" type="button" data-crm-tag-cancel="1">Cancel</button>
  </form>`;
}

function renderPurchasesTab(profile) {
  const invoices = profile.invoices || [];
  const form = `<form class="crm-quick-form" data-crm-inline-form="invoice">
    <label class="field"><span>Laptop / Item</span><input name="item_or_device" type="text" required placeholder="e.g. ThinkPad T14" /></label>
    <label class="field"><span>Invoice No.</span><input name="invoice_number" type="text" placeholder="INV-101" /></label>
    <label class="field"><span>Date</span><input name="invoice_date" type="date" /></label>
    <label class="field"><span>Total (INR)</span><input name="total_amount" type="number" min="0" step="0.01" required placeholder="25000" /></label>
    <label class="field"><span>Warranty (Months)</span><input name="warranty_months" type="number" min="0" max="60" value="6" /></label>
    <label class="field"><span>Warranty Expiry (Optional)</span><input name="warranty_expires_at" type="date" /></label>
    <label class="field"><span>Notes</span><input name="notes" type="text" placeholder="GST invoice note" /></label>
    <div class="crm-quick-form-actions"><button class="button button-primary button-small" type="submit">＋ Add Purchase / Invoice</button></div>
  </form>`;
  const rows = invoices.length ? invoices.map((inv) => `
    <article class="crm-record-card">
      <div class="crm-record-head">
        <strong>${escapeHtml(inv.item_or_device || inv.item_name || "Purchase")} ${inv.invoice_number ? `· #${escapeHtml(inv.invoice_number)}` : ""}</strong>
        <span class="crm-card-value">${escapeHtml(formatInr(inv.total_amount || inv.amount))}</span>
      </div>
      <div class="crm-record-meta">Date: ${escapeHtml(formatDateShort(inv.invoice_date || inv.created_at))} · GST: ${escapeHtml(formatInr(inv.gst_amount || 0))} · Warranty: ${escapeHtml(String(inv.warranty_months ?? 0))}m${inv.warranty_expires_at ? ` (Expires ${escapeHtml(formatDateShort(inv.warranty_expires_at))})` : ""}${inv.notes ? ` · ${escapeHtml(inv.notes)}` : ""}</div>
    </article>`).join("") : '<div class="empty-inline">No purchases or GST invoices logged yet.</div>';
  return `${form}<div class="crm-records-list">${rows}</div>`;
}

function renderRepairsTab(profile) {
  const repairs = profile.repairs || [];
  const form = `<form class="crm-quick-form" data-crm-inline-form="repair">
    <label class="field"><span>Device Model</span><input name="device_model" type="text" required placeholder="e.g. Dell Latitude 5420" /></label>
    <label class="field"><span>Issue</span><input name="issue" type="text" required placeholder="Screen / Hinge / Battery" /></label>
    <label class="field"><span>Stage</span><select name="status"><option value="lead">Lead</option><option value="in_progress">In Progress</option><option value="completed">Completed</option></select></label>
    <label class="field"><span>Amount (INR)</span><input name="amount" type="number" min="0" step="0.01" value="0" /></label>
    <label class="field"><span>Warranty (Months)</span><input name="warranty_months" type="number" min="0" max="36" value="3" /></label>
    <label class="field"><span>Repair Date</span><input name="repair_date" type="date" /></label>
    <div class="crm-quick-form-actions"><button class="button button-primary button-small" type="submit">＋ Add Repair</button></div>
  </form>`;
  const rows = repairs.length ? repairs.map((rep) => `
    <article class="crm-record-card">
      <div class="crm-record-head">
        <strong>${escapeHtml(rep.device_model || "Device")} — ${escapeHtml(rep.issue || "Repair")}</strong>
        <span class="crm-pill crm-pill-neutral">${escapeHtml(rep.status || "lead")} · ${escapeHtml(formatInr(rep.amount || 0))}</span>
      </div>
      <div class="crm-record-meta">Date: ${escapeHtml(formatDateShort(rep.repaired_at || rep.repair_date || rep.created_at))} · Warranty: ${escapeHtml(String(rep.warranty_months ?? 0))}m${rep.notes ? ` · ${escapeHtml(rep.notes)}` : ""}</div>
    </article>`).join("") : '<div class="empty-inline">No repair jobs recorded yet.</div>';
  return `${form}<div class="crm-records-list">${rows}</div>`;
}

function renderVisitsTab(profile) {
  const visits = profile.visits || [];
  const form = `<form class="crm-quick-form" data-crm-inline-form="visit">
    <label class="field"><span>Visit Date</span><input name="visit_date" type="date" /></label>
    <label class="field"><span>Purpose</span><input name="purpose" type="text" required placeholder="Inquiry, pickup, checkup…" /></label>
    <label class="field"><span>Notes</span><input name="notes" type="text" placeholder="Outcome or follow-up" /></label>
    <div class="crm-quick-form-actions"><button class="button button-primary button-small" type="submit">＋ Log Visit</button></div>
  </form>`;
  const rows = visits.length ? visits.map((v) => `
    <article class="crm-record-card">
      <div class="crm-record-head"><strong>${escapeHtml(v.purpose || "Shop Visit")}</strong><small>${escapeHtml(formatDateShort(v.visited_at || v.visit_date || v.created_at))}</small></div>
      ${v.notes ? `<div class="crm-record-meta">${escapeHtml(v.notes)}</div>` : ""}
    </article>`).join("") : '<div class="empty-inline">No store visits logged yet.</div>';
  return `${form}<div class="crm-records-list">${rows}</div>`;
}

function renderReferralsTab(profile) {
  const referrals = profile.referrals || [];
  const form = `<form class="crm-quick-form" data-crm-inline-form="referral">
    <label class="field"><span>Referred Friend Name</span><input name="referred_name" type="text" required placeholder="Name" /></label>
    <label class="field"><span>Friend Phone</span><input name="referred_phone" type="tel" required placeholder="+91 98..." /></label>
    <label class="field"><span>Notes</span><input name="notes" type="text" placeholder="Bought laptop / repair" /></label>
    <div class="crm-quick-form-actions"><button class="button button-primary button-small" type="submit">＋ Add Referral</button></div>
  </form>`;
  const rows = referrals.length ? referrals.map((r) => `
    <article class="crm-record-card">
      <div class="crm-record-head"><strong>${escapeHtml(r.referred_name || r.customer_name || "Referral")}</strong><small>${escapeHtml(formatPhoneDisplay(r.referred_phone || r.phone))}</small></div>
      <div class="crm-record-meta">${escapeHtml(formatDateShort(r.created_at))}${r.notes ? ` · ${escapeHtml(r.notes)}` : ""}</div>
    </article>`).join("") : '<div class="empty-inline">No referrals recorded yet.</div>';
  return `${form}<div class="crm-records-list">${rows}</div>`;
}

export function renderProfile({ profile, activeTab, tagEditor, containerEl, hasToken }) {
  if (!containerEl) return;
  if (!hasToken) {
    containerEl.innerHTML = '<div class="crm-placeholder">Enter the admin API token in Settings to view and manage CRM records.</div>';
    return;
  }
  if (!profile) {
    containerEl.innerHTML = '<div class="crm-placeholder">Select a customer on the left, add one, or import from Vyapar.</div>';
    return;
  }
  const name = profile.customer_name || "Unnamed customer";
  const referredBy = profile.referred_by && typeof profile.referred_by === "object"
    ? (profile.referred_by.customer_name || profile.referred_by.phone || "")
    : String(profile.referred_by || "");
  const waActive = Boolean(profile.conversation_id || String(profile.source || "").includes("whatsapp") || profile.canonical_phone);
  const tabBody = activeTab === "repairs" ? renderRepairsTab(profile)
    : activeTab === "visits" ? renderVisitsTab(profile)
      : activeTab === "referrals" ? renderReferralsTab(profile)
        : renderPurchasesTab(profile);
  containerEl.innerHTML = `
    <div class="crm-profile-header">
      <div>
        <div class="crm-profile-identity">
          <span class="avatar">${escapeHtml(initialsFor(name))}</span>
          <div>
            <h2>${escapeHtml(name)}</h2>
            <div class="crm-profile-sub">
              <span>${escapeHtml(formatPhoneDisplay(profile.phone))}</span>
              ${waActive ? '<span class="crm-pill crm-pill-wa">WhatsApp Active</span>' : ""}
              ${profile.device_model ? `<span>· ${escapeHtml(profile.device_model)}</span>` : ""}
              ${profile.warranty_expires_at ? `<span>· Warranty: ${escapeHtml(formatDateShort(profile.warranty_expires_at))}</span>` : ""}
            </div>
          </div>
        </div>
        <div class="crm-stage-row">${stageBadge("Sales", profile.sales_stage)}${stageBadge("Repair", profile.repair_stage)}</div>
        <div class="crm-tags-section">
          ${(profile.tags || []).map(tagChipHtml).join("")}
          <button type="button" class="small-action" data-crm-tag-add="1">＋ Add Tag</button>
        </div>
        ${tagEditorHtml(tagEditor)}
      </div>
      <div class="crm-profile-actions">
        <button type="button" class="button button-primary button-small" data-crm-profile-action="open-chat">💬 Chat on WhatsApp</button>
        <button type="button" class="button button-secondary button-small" data-crm-profile-action="attach-gst">Attach GST PDF</button>
      </div>
    </div>
    <div class="crm-metrics-grid">
      <div class="crm-metric-card"><span>Purchases</span><strong>${escapeHtml(formatInr(profile.purchases_total))}</strong><small>${Number(profile.closed_sales || 0)} closed deals</small></div>
      <div class="crm-metric-card"><span>Repairs</span><strong>${escapeHtml(formatInr(profile.repairs_total))}</strong><small>${Number(profile.completed_repairs || 0)} done · ${Number(profile.in_progress_repairs || 0)} active</small></div>
      <div class="crm-metric-card"><span>Visits</span><strong>${Number(profile.visits_count || 0)}</strong><small>Last: ${escapeHtml(formatDateShort(profile.last_visited || profile.last_visited_at))}</small></div>
      <div class="crm-metric-card"><span>Referrals</span><strong>${Number(profile.referrals_count || 0)}</strong><small>${referredBy ? `By ${escapeHtml(referredBy)}` : "Referred friends"}</small></div>
    </div>
    <div class="crm-tabs">
      <button type="button" class="crm-tab-btn${activeTab === "purchases" ? " selected" : ""}" data-crm-tab="purchases">Purchases &amp; GST Invoices</button>
      <button type="button" class="crm-tab-btn${activeTab === "repairs" ? " selected" : ""}" data-crm-tab="repairs">Repairs</button>
      <button type="button" class="crm-tab-btn${activeTab === "visits" ? " selected" : ""}" data-crm-tab="visits">Visits</button>
      <button type="button" class="crm-tab-btn${activeTab === "referrals" ? " selected" : ""}" data-crm-tab="referrals">Referrals</button>
    </div>
    <div>${tabBody}</div>`;
}
