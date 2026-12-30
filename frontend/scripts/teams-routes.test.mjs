import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { PATTERNS, paths, pathForSection, sectionOfPath } from "../src/routes.mjs";
import { AREAS, activeArea, activeItem, areaItems, areaPath, needsLogin } from "../src/shell-nav.mjs";
import { pageItems } from "../src/command-items.mjs";
import { skeletonKind } from "../src/skeleton-kind.mjs";
import { navGroup } from "../src/workspace-sections.mjs";

const ID = "6f1c2d3e-0000-4000-8000-000000000001";
const src = (name) => readFileSync(new URL(`../src/${name}`, import.meta.url), "utf8");

test("投研群组 has two addresses: the list and one room", () => {
  assert.equal(PATTERNS.teams, "/teams");
  assert.equal(PATTERNS.team, "/teams/:teamId");
  assert.equal(paths.teams(), "/teams");
  assert.equal(paths.team(ID), `/teams/${ID}`);
  assert.equal(paths.team("a b/c"), "/teams/a%20b%2Fc");
});

test("the address is its own area, the owner's alone, with no sub-pages", () => {
  assert.ok(AREAS.includes("teams"));
  for (const path of ["/teams", `/teams/${ID}`]) {
    assert.equal(sectionOfPath(path), "teams", path);
    assert.equal(activeArea(path), "teams", path);
    assert.equal(activeItem(path), null, path);
    assert.equal(needsLogin(path), true, path);
  }
  assert.equal(navGroup("teams"), "teams");
  assert.deepEqual(areaItems("teams"), []);
  assert.equal(areaPath("teams"), "/teams");
  assert.equal(pathForSection("teams"), "/teams");
});

test("other areas keep their place", () => {
  assert.equal(activeArea("/chat"), "chat");
  assert.equal(activeArea("/research"), "research");
  assert.equal(activeArea("/routines"), "routines");
  assert.equal(activeArea("/backstage"), "backstage");
  assert.equal(needsLogin("/chat"), false);
  assert.equal(needsLogin("/research"), false);
  assert.equal(skeletonKind("/teams"), "rows");
  assert.equal(skeletonKind(`/teams/${ID}`), "messages");
});

test("the palette offers the page to the owner and not to a guest", () => {
  assert.ok(pageItems({ personal: true }).some((page) => page.path === "/teams"));
  assert.ok(!pageItems({ personal: false }).some((page) => page.path.startsWith("/teams")));
});

test("the router answers both addresses with TeamPage, and the owner's navigation lists the entry", () => {
  const router = src("app/router.tsx");
  assert.match(router, /\{ path: PATTERNS\.teams, \.\.\.page\(\(\) => import\("\.\/teams\/TeamPage"\), "TeamPage"\) \}/);
  assert.match(router, /\{ path: PATTERNS\.team, \.\.\.page\(\(\) => import\("\.\/teams\/TeamPage"\), "TeamPage"\) \}/);
  // the sidebar entry sits in the owner's branch of the chat section (next to 新建 bot); a guest's branch has none
  const sidebar = src("app/shell/AppSidebar.tsx");
  const personalBranch = sidebar.slice(sidebar.indexOf("{props.personal ? <>"), sidebar.indexOf("</> : <SidebarMenuItem>"));
  assert.match(personalBranch, /<NavLeaf area="teams" props=\{props\} \/>/);
  assert.equal((sidebar.match(/<NavLeaf area="teams"/g) ?? []).length, 1);
  // the phone: under 更多, owner only, and 更多 is marked on the page
  const more = src("app/shell/MoreDrawer.tsx");
  assert.match(more, /data-testid="more-teams"/);
  assert.match(more, /\{props\.personal && <>\s*<p className=\{sectionTitle\}>\{t\("投研群组"\)\}<\/p>/);
  assert.match(src("app/shell/MobileTabBar.tsx"), /area === "teams"/);
});
