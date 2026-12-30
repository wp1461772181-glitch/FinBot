// Pure helpers for TeamLineup (投研群组 5.x): the group-only model choice and the lineup suggestion (asked of one chosen member, not a leader).  Nothing here touches the network or the DOM.

/** The Select's stand-in for "no group model" (Radix Select refuses an empty value). */
export const DEFAULT_MODEL_VALUE = "__bot_default__";
/** From this many different model settings among the assistants, the caution about cost shows. */
export const MANY_MODELS = 3;
export const MAX_MEMBERS = 6;
export const MAX_ROLE = 40;
export const MAX_NAME = 40;

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;

const text = value => (typeof value === "string" ? value.trim() : "");

/** The model Select's value for the group's model (null: follow each assistant's own). */
export function modelValue(model) {
  return typeof model === "string" && model !== "" ? model : DEFAULT_MODEL_VALUE;
}

/** The group's model for a Select value (the default option means null). */
export function modelFromValue(value) {
  return value === DEFAULT_MODEL_VALUE || typeof value !== "string" || value === "" ? null : value;
}

/**
 * The options of the model Select, from the catalog (`[{name, display_name, key_status}]`).  A model whose key is missing stays listed but cannot be
 * picked.  A model already chosen that the catalog no longer has stays listed too (flagged `missing`), so the choice is never changed silently.
 */
export function modelOptions(models, current) {
  const seen = new Set();
  const options = [];
  for (const item of Array.isArray(models) ? models : []) {
    const name = text(item?.name);
    if (!name || seen.has(name)) continue;
    seen.add(name);
    options.push({ value: name, label: text(item.display_name) || name, disabled: item.key_status === "missing" && name !== current, keyMissing: item.key_status === "missing", missing: false });
  }
  if (typeof current === "string" && current && !seen.has(current)) options.push({ value: current, label: current, disabled: false, keyMissing: false, missing: true });
  return options;
}

/** How many different model settings the assistants carry (an assistant without its own model counts as one setting, the server default). */
export function distinctModels(bots) {
  const set = new Set();
  for (const bot of Array.isArray(bots) ? bots : []) set.add(text(bot?.model) || "");
  return set.size;
}

/** Which note the model block shows: `override` (a group model is set), `many` (no group model, many different ones), or `none`. */
export function modelNote(bots, model) {
  if (typeof model === "string" && model) return "override";
  return distinctModels(bots) >= MANY_MODELS ? "many" : "none";
}

/** What is missing before the lineup can be asked for (`[]` when nothing is): "host" is any chosen member to ask (the first one unless another is set), not a leader. */
export function suggestMissing(hostId, topic) {
  const missing = [];
  if (!UUID.test(text(hostId))) missing.push("host");
  if (!text(topic)) missing.push("topic");
  return missing;
}

/** The sentence that says what is still missing (empty when nothing is). */
export function suggestHint(missing) {
  const list = Array.isArray(missing) ? missing : [];
  if (list.length >= 2) return "先选好至少一位成员并填写话题，才能让 AI 推荐阵容。";
  if (list[0] === "host") return "先选好至少一位成员，才能让 AI 推荐阵容。";
  if (list[0] === "topic") return "先填写话题，才能让 AI 推荐阵容。";
  return "";
}

/** The note under the model Select, per `modelNote`. */
export const MODEL_NOTES = Object.freeze({
  override: "本群组的每位成员都会用这个模型，按它的价格计费，包括判断要不要发言、发言和调研；只对本群组生效，不会改动助手自己的模型设置。",
  many: "这些助手各自用了多种不同的模型。每位符合条件的成员都会用自己的模型判断要不要发言，发言、调研和重新判断还会产生额外调用，可能分别按不同价格计费。需要时可在此统一选一个，只对本群组生效。",
  none: "不选时，每位成员沿用自己的模型来判断和发言；选了只对本群组生效。",
});

/** The exact request body of POST /agent-chat/team-suggestion: the host, the topic and the group model, nothing else. */
export function suggestBody(hostId, topic, model) {
  return { host_id: text(hostId), topic: text(topic), model: typeof model === "string" && model ? model : null };
}

/** A key for "the same question": a reply whose key differs from the form's now was asked about something the user has since changed. */
export function suggestKey(hostId, topic, model) {
  return JSON.stringify(suggestBody(hostId, topic, model));
}

/**
 * Check the host's reply `{name, members}` against the bots the owner has and the host that was asked.  Returns `{name, members}` with the host first
 * and each bot once, or null when the reply cannot be a lineup (not an object, a bot the owner does not have, no host, fewer than 2 or more than 6).
 */
export function readSuggestion(raw, bots, hostId) {
  if (!raw || typeof raw !== "object" || !Array.isArray(raw.members)) return null;
  const known = new Set((Array.isArray(bots) ? bots : []).map(bot => bot?.id));
  const members = [];
  const seen = new Set();
  for (const item of raw.members) {
    const id = text(item?.bot_id);
    if (!UUID.test(id) || !known.has(id)) return null;
    if (seen.has(id)) continue;
    seen.add(id);
    members.push({ bot_id: id, role: text(item?.role).slice(0, MAX_ROLE) });
  }
  const host = members.find(member => member.bot_id === hostId);
  if (!host || members.length < 2 || members.length > MAX_MEMBERS) return null;
  return { name: text(raw.name).slice(0, MAX_NAME), members: [host, ...members.filter(member => member !== host)] };
}
