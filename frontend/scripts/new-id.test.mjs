import assert from "node:assert/strict";
import test from "node:test";
import { webcrypto } from "node:crypto";
import { httpsAddress, newId } from "../src/new-id.mjs";

test("an id without crypto.randomUUID (a page on plain http) is still a random v4 UUID", () => {
  const plain = { getRandomValues: (array) => webcrypto.getRandomValues(array) };
  const a = newId(plain), b = newId(plain);
  assert.match(a, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.notEqual(a, b);
  assert.equal(newId({ randomUUID: () => "native", getRandomValues: () => { throw new Error("unused"); } }), "native");
});

test("a page on http goes to the same address on https; local addresses and https stay", () => {
  const at = (protocol, hostname) => ({ protocol, hostname, host: hostname, pathname: "/", search: "?a=1", hash: "#/chat" });
  assert.equal(httpsAddress(at("http:", "finbotai.me")), "https://finbotai.me/?a=1#/chat");
  assert.equal(httpsAddress(at("https:", "finbotai.me")), null);
  for (const local of ["localhost", "127.0.0.1", "app.localhost", "api.example.test"]) assert.equal(httpsAddress(at("http:", local)), null);
});
