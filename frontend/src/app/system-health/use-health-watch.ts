import { useEffect, useRef } from "react";
import { notify } from "@/components/state/notify";
import { translatePhrase } from "../../i18n";
import { getSystemHealth } from "../../api/system-health";
import { AREA_LABELS, MODEL_ACTION, OTHER_ACTION, WARNING_TITLE, WARNING_VIEW, reconcileNotices, usesModelSettings } from "./health-model.mjs";

const STORE_KEY = "market-evidence-agent:system-health-warned:v1";
export const HEALTH_POLL_MS = 5 * 60 * 1000;

function readStore(): Record<string, number> {
  try { const value = JSON.parse(localStorage.getItem(STORE_KEY) ?? "{}"); return value && typeof value === "object" ? value : {}; } catch { return {}; }
}

/**
 * While the owner has the app open, on any page: read the passive health now and every few minutes, and show one non-blocking warning for each
 * continuing fault (reconcileNotices keeps it to once per fault across refreshes and reloads, and starts over after a recovery).  Reads only;
 * a failed read is silent, and nothing is ever sent outside the app.
 */
export function useSystemHealthWatch(personal: boolean, open: () => void) {
  const openRef = useRef(open); openRef.current = open;
  useEffect(() => {
    if (!personal) return;
    let stopped = false;
    let controller: AbortController | null = null;
    const check = async () => {
      if (document.visibilityState === "hidden") return;
      controller?.abort();
      controller = new AbortController();
      try {
        const health = await getSystemHealth(controller.signal);
        if (stopped) return;
        const { notify: fresh, next } = reconcileNotices(readStore(), health, Date.now());
        try { localStorage.setItem(STORE_KEY, JSON.stringify(next)); } catch { /* the warning may repeat after a reload */ }
        if (!fresh.length) return;
        const names = fresh.map((area) => translatePhrase(AREA_LABELS[area.id as keyof typeof AREA_LABELS] ?? area.id)).join("、");
        const action = fresh.some((area) => usesModelSettings(area.id)) ? MODEL_ACTION : OTHER_ACTION;
        notify.info(`${translatePhrase(WARNING_TITLE)}：${names}`, { id: "system-health", description: translatePhrase(action), duration: 10000, action: { label: translatePhrase(WARNING_VIEW), onClick: () => openRef.current() } });
      } catch { /* offline or not readable: try again at the next poll */ }
    };
    void check();
    const timer = window.setInterval(() => void check(), HEALTH_POLL_MS);
    const visible = () => { if (document.visibilityState === "visible") void check(); };
    document.addEventListener("visibilitychange", visible);
    return () => { stopped = true; controller?.abort(); window.clearInterval(timer); document.removeEventListener("visibilitychange", visible); };
  }, [personal]);
}
