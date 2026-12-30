import { ApiError } from "../../api/base";
import { ownerJson } from "../../api/owner";
import { translatePhrase } from "../../i18n";
import {
  MODES, MODE_PHRASE, cleanConfig, configProblem, controlProblem, isUuid, noteProblem, normalizeRoom, normalizeRooms, sendProblem, teamErrorMessage,
  type Config, type Control, type Mode, type NoteInput, type Room, type Send, type TeamScope,
} from "./team-wire.mjs";

export type {
  Config, Control, Job, JobActivity, JobStatus, Member, Mode, Msg, MsgKind, Note, NoteInput, Room, Run, RunStatus, Schedule, ScheduleKind, Send, Source,
} from "./team-wire.mjs";

// 投研群组 (owner only): /agent-chat/teams.  Every reply is cleaned by team-wire.mjs (private "_" keys stripped); a request that
// cannot be valid is refused here; a failure reaches the page as one Chinese sentence, never the server's own wording.

export const modes: Mode[] = [...MODES];

export function modeLabel(mode: Mode): string { return translatePhrase(MODE_PHRASE[mode] ?? MODE_PHRASE.host); }

const UNREADABLE = "服务返回的内容无法识别，请稍后重试。";

function fail(message: string, status?: number): ApiError { return new ApiError(translatePhrase(message), status); }

async function call(scope: TeamScope, path: string, init: { method?: string; body?: unknown; signal?: AbortSignal } = {}): Promise<unknown> {
  try {
    return await ownerJson<unknown>(path, init, translatePhrase(teamErrorMessage(500, scope)));
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") throw error;
    if (error instanceof ApiError) throw fail(teamErrorMessage(error.status, scope), error.status);
    if (error instanceof TypeError) throw fail(teamErrorMessage(undefined, scope));
    throw fail(UNREADABLE);
  }
}

function room(reply: unknown): Room {
  const clean = normalizeRoom(reply);
  if (!clean) throw fail(UNREADABLE);
  return clean;
}

function teamPath(id: string, tail = ""): string {
  if (!isUuid(id)) throw fail(teamErrorMessage(404, "get"), 404);
  return `teams/${id.toLowerCase()}${tail}`;
}

function refuse(problem: string | null): void { if (problem) throw fail(problem, 422); }

export async function listTeams(signal?: AbortSignal): Promise<Room[]> {
  const rooms = normalizeRooms(await call("list", "teams", { signal }));
  if (!rooms) throw fail(UNREADABLE);
  return rooms;
}

export async function getTeam(id: string, signal?: AbortSignal): Promise<Room> {
  return room(await call("get", teamPath(id), { signal }));
}

export async function createTeam(config: Config): Promise<Room> {
  const body = cleanConfig(config);
  refuse(configProblem(body));
  return room(await call("create", "teams", { method: "POST", body }));
}

export async function updateTeam(id: string, config: Config, version: number): Promise<Room> {
  const path = teamPath(id);
  const body = cleanConfig(config);
  refuse(Number.isInteger(version) ? configProblem(body) : "群组版本无效，请刷新页面后重试。");
  return room(await call("save", path, { method: "PATCH", body: { ...body, version } }));
}

export async function sendTeam(id: string, body: Send): Promise<Room> {
  const path = teamPath(id, "/messages");
  refuse(sendProblem(body));
  const { text, mentions, quote_ids, mode, rounds, request_id } = body;
  return room(await call("send", path, { method: "POST", body: { text, mentions, quote_ids, mode, rounds, request_id } }));
}

export async function controlTeam(id: string, body: Control): Promise<Room> {
  const path = teamPath(id, "/control");
  refuse(controlProblem(body));
  const { action, run_id, task_id, bot_id } = body;
  return room(await call("control", path, { method: "POST", body: { action, run_id, ...(task_id ? { task_id } : {}), ...(bot_id ? { bot_id } : {}) } }));
}

export async function addNote(id: string, body: NoteInput): Promise<Room> {
  const path = teamPath(id, "/notes");
  refuse(noteProblem(body));
  const { text, symbol, message_id } = body;
  return room(await call("note", path, { method: "POST", body: { text, symbol: symbol.trim(), message_id } }));
}

export async function removeNote(id: string, noteId: string): Promise<Room> {
  const path = teamPath(id, `/notes/${encodeURIComponent(noteId)}`);
  if (!isUuid(noteId)) throw fail(teamErrorMessage(404, "note"), 404);
  return room(await call("note", path, { method: "DELETE" }));
}
