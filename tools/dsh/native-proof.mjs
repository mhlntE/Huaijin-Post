const size = 512;
const runtimeSources = new Set(['runtime-context', 'ptc-mode', 'skill-catalog', 'time-context']);
export const reference = /^[0-9a-f]{32}$/;
export const noticePattern = /^HJPOST\/1 (BIND|MAIL) ([0-9a-f]{32})$/;
export const finalPattern = /^HJPOST\/1 (BOUND|ACK|SEND) ([0-9a-f]{32}) ([0-9a-f]{32})$/;

function plainText(content) {
  if (!Array.isArray(content)) return undefined;
  let text;
  for (const part of content) {
    if (part?.type === 'thinking' || part?.type === 'reasoning') continue;
    if (part?.type !== 'text' || typeof part.text !== 'string' || text !== undefined) return undefined;
    text = part.text;
  }
  return text;
}

export async function snapshot(session, baseline) {
  const until = session?.seq;
  if (!Number.isSafeInteger(until) || until < 0) throw new Error('dsh_post_events');
  const from = baseline ?? Math.max(0, until - size);
  if (!Number.isSafeInteger(from) || from < 0 || until < from || until - from > size) {
    throw new Error('dsh_post_event_window');
  }
  const events = await session.readEvents(from, until);
  if (!Array.isArray(events) || events.length > size) throw new Error('dsh_post_event_window');
  return events;
}

export function findOpenTurn(events) {
  let open;
  for (const event of events) {
    if (event.type === 'turn/start' && Number.isSafeInteger(event.data?.turn) && Number.isSafeInteger(event.seq)) {
      open = {turn: event.data.turn, baseline: event.seq};
    } else if (event.type === 'turn/end') open = undefined;
  }
  return open;
}

export function inspect(events, {turn: expectedTurn, notice, messageId, final, minItem = 0}) {
  let turn;
  let selected = false;
  let foreign = false;
  let terminal;
  for (const event of events) {
    if (event.type === 'turn/start') {
      if (selected) return {state: 'unverified'};
      turn = event.data?.turn;
      foreign = false;
      terminal = undefined;
      selected = Number.isSafeInteger(turn) && notice === undefined && expectedTurn === turn;
    } else if (Number.isSafeInteger(turn) && event.type === 'user/message' && notice !== undefined) {
      const message = event.data;
      if (!selected && message?.id === messageId && message.source?.kind === 'hjpost-notice'
          && plainText(message.content) === notice) selected = true;
      else if (!runtimeSources.has(message?.source?.kind)) foreign = true;
    } else if (event.type === 'assistant/message' && selected && event.data?.turn === turn) {
      terminal = {
        item: event.seq,
        text: event.data.interrupted ? undefined : plainText(event.data.message?.content),
      };
    } else if (event.type === 'assistant/attempt' && selected && event.data?.turn === turn) {
      terminal = undefined;
    } else if (event.type === 'turn/end' && event.data?.turn === turn) {
      if (selected) {
        if (event.data.reason?.kind === 'completed' && !foreign
            && (expectedTurn === undefined || turn === expectedTurn)
            && typeof final === 'string' && terminal?.text === final
            && Number.isSafeInteger(terminal.item) && terminal.item >= minItem) {
          return {state: 'verified', turn: String(turn), item: String(terminal.item)};
        }
        return {state: 'unverified'};
      }
      turn = undefined;
    }
  }
  return selected && !foreign && (expectedTurn === undefined || turn === expectedTurn)
    ? {state: 'started', turn} : {state: selected ? 'unverified' : 'queued'};
}
