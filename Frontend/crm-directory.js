import { escapeHtml, formatDateShort, formatInr, formatPhoneDisplay, initialsFor } from "./crm-api.js";

function matchesFilter(customer, filter) {
  if (!filter || filter === "all") return true;
  const sales = String(customer.sales_stage || "none").toLowerCase();
  const repair = String(customer.repair_stage || "none").toLowerCase();
  const source = String(customer.source || "manual").toLowerCase();
  if (filter.startsWith("sales:")) return sales === filter.slice(6);
  if (filter.startsWith("repair:")) return repair === filter.slice(7);
  if (filter === "source:whatsapp_bot") return source.includes("whatsapp") || Boolean(customer.conversation_id);
  if (filter === "source:vyapar") return source.includes("vyapar");
  return true;
}

function stageLabel(prefix, stage) {
  const val = String(stage || "none").toLowerCase();
  if (!val || val === "none") return "";
  const title = val.charAt(0).toUpperCase() + val.slice(1);
  return `<span class="crm-pill crm-pill-stage-${escapeHtml(val)}">${escapeHtml(prefix)}: ${escapeHtml(title)}</span>`;
}

function sourceLabel(source) {
  const val = String(source || "manual").toLowerCase();
  if (val.includes("whatsapp")) return '<span class="crm-pill crm-pill-wa">WhatsApp Bot</span>';
  if (val.includes("vyapar")) return '<span class="crm-pill crm-pill-vyapar">Vyapar</span>';
  return `<span class="crm-pill crm-pill-neutral">${escapeHtml(source || "Manual")}</span>`;
}

function tagClassForColor(color = "slate") {
  const allowed = new Set(["purple", "amber", "blue", "green", "rose", "slate"]);
  return allowed.has(color) ? `crm-tag-${color}` : "crm-tag-slate";
}

function renderTagPill(tag) {
  const color = String(tag.color || "slate").toLowerCase();
  const isHex = color.startsWith("#");
  const cls = isHex ? "crm-tag-chip" : `crm-tag-chip ${tagClassForColor(color)}`;
  const style = isHex ? `style="background:${escapeHtml(color)}18;color:${escapeHtml(color)};border-color:${escapeHtml(color)}44;"` : "";
  return `<span class="${cls}" ${style}>${escapeHtml(tag.label || tag.tag_key)}</span>`;
}

function cardValueMarkup(customer) {
  const totalInr = Number(customer.purchases_total || 0) + Number(customer.repairs_total || 0);
  if (totalInr > 0) return `<span class="crm-card-value">+${escapeHtml(formatInr(totalInr))}</span>`;
  const hasRepair = Number(customer.repairs_count || 0) > 0 || (customer.repair_stage && customer.repair_stage !== "none");
  if (hasRepair && customer.repair_stage !== "lead") {
    return '<span class="crm-card-value muted-val">Repair Only</span>';
  }
  return '<span class="crm-card-value muted-val">Lead</span>';
}

export function renderDirectory({ customers, selectedId, search, filter, listEl, countEl, filterContainer }) {
  if (filterContainer) {
    filterContainer.querySelectorAll("[data-crm-filter]").forEach((btn) => {
      btn.classList.toggle("selected", btn.dataset.crmFilter === filter);
    });
  }
  const query = String(search || "").trim().toLowerCase();
  const filtered = (customers || []).filter((c) => {
    if (!matchesFilter(c, filter)) return false;
    if (!query) return true;
    const hay = `${c.customer_name || ""} ${c.phone || ""} ${c.canonical_phone || ""} ${c.device_model || ""}`.toLowerCase();
    return hay.includes(query);
  });

  if (countEl) {
    countEl.textContent = `${filtered.length} customer${filtered.length === 1 ? "" : "s"}`;
  }
  if (!listEl) return;
  if (!filtered.length) {
    listEl.innerHTML = '<div class="empty-inline">No matching CRM customers found.</div>';
    return;
  }

  listEl.innerHTML = filtered.map((c) => {
    const name = c.customer_name || "Unnamed customer";
    const selected = c.id === selectedId ? " selected" : "";
    const visits = Number(c.visits_count || 0);
    const lastVisit = formatDateShort(c.last_visited || c.last_visited_at);
    const badges = [
      sourceLabel(c.source),
      stageLabel("Sales", c.sales_stage),
      stageLabel("Repair", c.repair_stage),
      ...(Array.isArray(c.tags) ? c.tags.slice(0, 3).map(renderTagPill) : []),
    ].filter(Boolean).join("");
    return `
      <button type="button" class="crm-client-card${selected}" data-crm-customer-id="${c.id}">
        <span class="avatar crm-card-avatar">${escapeHtml(initialsFor(name))}</span>
        <span class="crm-card-body">
          <span class="crm-card-top">
            <strong>${escapeHtml(name)}</strong>
            ${cardValueMarkup(c)}
          </span>
          <span class="crm-card-meta">
            <span>${escapeHtml(formatPhoneDisplay(c.phone))}</span>
            <span>· ${visits} visit${visits === 1 ? "" : "s"}</span>
            <span>· ${escapeHtml(lastVisit)}</span>
          </span>
          <span class="crm-card-badges">${badges}</span>
        </span>
      </button>`;
  }).join("");
}
