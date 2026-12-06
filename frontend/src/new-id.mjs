/** A random UUID (v4).  `crypto.randomUUID` only exists on https and localhost: on a page opened over plain http the chat
 *  crashed on it (12-06, the README's demo link landed on http).  `crypto.getRandomValues` exists everywhere and is as random. */
export function newId(source = globalThis.crypto) {
  if (typeof source?.randomUUID === "function") return source.randomUUID();
  const bytes = source.getRandomValues(new Uint8Array(16));
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = Array.from(bytes, (byte) => byte.toString(16).padStart(2, "0")).join("");
  return `${hex.slice(0, 8)}-${hex.slice(8, 12)}-${hex.slice(12, 16)}-${hex.slice(16, 20)}-${hex.slice(20)}`;
}

/** Where a page opened over plain http should go instead (the same address on https), or null when it should stay: a local
 *  address has no certificate, and https is already right. */
export function httpsAddress(location) {
  if (location.protocol !== "http:") return null;
  if (["localhost", "127.0.0.1", "[::1]"].includes(location.hostname) || location.hostname.endsWith(".localhost") || location.hostname.endsWith(".test")) return null;
  return `https://${location.host}${location.pathname}${location.search}${location.hash}`;
}
