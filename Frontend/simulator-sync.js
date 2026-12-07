import { publicFetch } from "./crm-api.js";

function initSimulatorSync() {
  const channel = typeof BroadcastChannel !== "undefined" ? new BroadcastChannel("expert_it_chat_sync") : null;
  let polling = false;

  async function syncActiveSimulator() {
    if (polling) return;
    const simView = document.querySelector('[data-view="simulator"]');
    const msgBox = document.getElementById("simulatorMessages");
    const banner = document.getElementById("simulatorPausedBanner");
    const select = document.getElementById("simulatorCustomerSelect");
    const cid = msgBox?.dataset.conversationId || select?.value || "";
    if (!simView?.classList.contains("active") || !cid) return;

    polling = true;
    try {
      const inbox = await publicFetch(`/simulator/inbox/${encodeURIComponent(cid)}`);
      const paused = inbox.bot_auto_reply === false;
      if (banner) banner.classList.toggle("hidden", !paused);

      const nextUpdated = String(inbox.updated_at || "");
      const nextCount = String((inbox.messages || []).length);
      const prevUpdated = String(msgBox.dataset.updatedAt || "");
      const prevCount = String(msgBox.dataset.msgCount || "0");
      const prevPaused = String(msgBox.dataset.botPaused || "false");

      if (nextUpdated !== prevUpdated || nextCount !== prevCount || String(paused) !== prevPaused) {
        msgBox.dataset.updatedAt = nextUpdated;
        msgBox.dataset.msgCount = nextCount;
        msgBox.dataset.botPaused = String(paused);
        window.dispatchEvent(new CustomEvent("app:reload-simulator-inbox", {
          detail: { conversationId: cid },
        }));
      }
    } catch {
      // Keep polling quietly when API is temporarily unreachable.
    } finally {
      polling = false;
    }
  }

  window.addEventListener("app:simulator-updated", (event) => {
    const cid = event.detail?.conversationId || document.getElementById("simulatorMessages")?.dataset.conversationId || "";
    if (channel && cid) {
      channel.postMessage({ type: "simulator_message", conversation_id: cid });
    }
  });

  window.addEventListener("app:page-change", (event) => {
    if (event.detail?.page === "simulator") {
      syncActiveSimulator();
    }
  });

  channel?.addEventListener("message", (event) => {
    const data = event.data || {};
    if (data.type === "thread_updated") {
      const currentCid = document.getElementById("simulatorMessages")?.dataset.conversationId || "";
      if (!data.conversation_id || data.conversation_id === currentCid) {
        syncActiveSimulator();
      }
    }
  });

  window.setInterval(syncActiveSimulator, 2000);
}

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", initSimulatorSync, { once: true });
} else {
  initSimulatorSync();
}
