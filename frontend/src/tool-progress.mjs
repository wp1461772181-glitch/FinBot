// Live progress of the lookups a turn runs side by side.  The server sends `tool_progress` {call_id, name, elapsed_ms, status: "ready"|"failed"} as each read
// finishes, before that call's own `tool_result`.  The progress is kept apart from the tool trace: the trace (and its final result) is never touched here.
// Pure functions only: no React, no DOM.
import { toolLabel } from "./agent-tool-labels.mjs";
import { KERNEL_TOOLS } from "./turn-progress.mjs";

const FINISHED = ["ready", "failed"];

/** A lookup started (its `tool_start`): the clock for its elapsed time while the server has not said anything yet. */
export function recordToolStart(progress, callId, now) {
  const map = progress ?? {};
  if (typeof callId !== "string" || !callId || map[callId]) return map;
  return { ...map, [callId]: { startedAt: now } };
}

/** A `tool_progress` event.  One entry per call_id, so a repeated event never makes a second row; an unusable event changes nothing. */
export function recordToolProgress(progress, data) {
  const map = progress ?? {};
  if (!data || typeof data.call_id !== "string" || !data.call_id) return map;
  if (!FINISHED.includes(data.status)) return map;
  const elapsed = Number(data.elapsed_ms);
  if (!Number.isFinite(elapsed) || elapsed < 0) return map;
  const before = map[data.call_id];
  if (before && before.state === data.status && before.elapsedMs === elapsed) return map;
  return { ...map, [data.call_id]: { ...before, state: data.status, elapsedMs: elapsed } };
}

/**
 * One row per lookup that is still running (its result has not come): `state` is "running", or "ready" / "failed" once the server said its read ended.
 * `elapsedMs` is the server's figure when it gave one, else the time since the lookup started, else null.  Once a lookup has its result it has no row:
 * the trace shows it as it always did.
 */
export function toolProgressRows(toolTrace, progress, now) {
  const rows = [], seen = new Set();
  for (const item of Array.isArray(toolTrace) ? toolTrace : []) {
    if (!item || item.status !== "running" || typeof item.call_id !== "string" || seen.has(item.call_id)) continue;
    if (typeof item.name !== "string" || !item.name || KERNEL_TOOLS.includes(item.name)) continue;
    seen.add(item.call_id);
    const entry = progress?.[item.call_id];
    const elapsedMs = typeof entry?.elapsedMs === "number" ? entry.elapsedMs : typeof entry?.startedAt === "number" ? Math.max(0, now - entry.startedAt) : null;
    rows.push({ id: item.call_id, label: toolLabel(item.name), state: entry?.state ?? "running", elapsedMs });
  }
  return rows;
}

const STATE_TEXT = { running: "查询中", ready: "已取回，整理中", failed: "没取到" };

/** The words of a row: label, state, seconds.  `t` translates the label and the state; `seconds` is the formatted time (or ""). */
export function toolProgressText(row, seconds, t = (text) => text) {
  const parts = [t(row.label), t(STATE_TEXT[row.state] ?? STATE_TEXT.running)];
  if (seconds) parts.push(`${seconds} ${t("秒")}`);
  return parts.join(" · ");
}
