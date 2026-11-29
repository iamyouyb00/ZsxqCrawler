export const TERMINAL_TASK_STATUSES = new Set(['completed', 'failed', 'cancelled', 'unknown']);

export function isTerminalTaskStatus(status?: string | null): boolean {
  return Boolean(status && TERMINAL_TASK_STATUSES.has(status));
}

/** SSE 重连可能重发事件；在事件回调中认领 id，无 id 的旧协议消息始终保留。 */
export function claimUniqueLogEvent(
  eventId: string | number | undefined,
  seenEventIds: Set<string>,
): boolean {
  if (eventId === undefined || eventId === '') return true;
  const key = String(eventId);
  if (seenEventIds.has(key)) return false;
  seenEventIds.add(key);
  return true;
}
