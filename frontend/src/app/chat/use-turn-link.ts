import { useCallback, useRef } from "react";
import { useLocation, useNavigate } from "react-router";
import type { HistoryHit } from "../../api/history-search";
import { historyJumpStore } from "../../history-jump-store.mjs";
import { newJump } from "../../history-jump.mjs";
import { turnTarget } from "../today/today-model.mjs";
import { useWorkspace } from "../workspace";

/**
 * Open a hit at its exact turn from any page of the owner's app (the chat page's HistorySearch carries the jump out: it opens the bot's line or the
 * conversation, loads older pages until the turn is there, and lands on it).  Starts the jump, then goes to the bot's line (/chat for the default bot)
 * or the conversation's page; already there, nothing is navigated.  A hit that names no turn only opens the page.  Never sends or edits anything.
 */
export function useTurnLink(): (hit: HistoryHit) => void {
  const navigate = useNavigate(), here = useLocation().pathname, bots = useWorkspace().bots.bots;
  const latest = useRef({ navigate, here, bots });
  latest.current = { navigate, here, bots };
  return useCallback((hit: HistoryHit) => {
    const { navigate: go, here: from, bots: list } = latest.current;
    const target = turnTarget(hit, list);
    if (target.jump) historyJumpStore.start({ ...newJump({ ...hit, botId: target.botId }, { path: target.path, now: Date.now() }), startPath: from });
    if (target.path !== from) go(target.path);
  }, []);
}
