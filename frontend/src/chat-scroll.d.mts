export type ScrollMetrics = { scrollHeight: number; scrollTop: number; clientHeight: number };
export const FOLLOW_SLACK: number;
export function distanceFromBottom(metrics: ScrollMetrics): number;
export function nextFollowing(following: boolean, last: ScrollMetrics, now: ScrollMetrics, slack?: number): boolean;
export function bottomScrollTop(metrics: ScrollMetrics): number;
export function keepPositionAfterPrepend(before: { scrollHeight: number; scrollTop: number }, afterScrollHeight: number): number;
export function newestOwnKey(messages: ReadonlyArray<{ role: string; client_key?: string }>): string | null;
export function reachedBottom(was: boolean, is: boolean, last: ScrollMetrics, now: ScrollMetrics): boolean;
export function pinPlan(metrics: ScrollMetrics, answerTop: number | null): { top: number; hold: boolean };
