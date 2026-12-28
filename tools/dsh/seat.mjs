import {findOpenTurn, finalPattern, inspect, noticePattern, reference, snapshot} from './native-proof.mjs';

const challengeLifetime = 10 * 60 * 1000;
const expectedVerb = {confirm:'BOUND', ack:'ACK', send:'SEND'};
const operationNames = ['whoami', 'inbox', 'status', 'send', 'confirm', 'receive', 'ack'];
const deliveryVerb = {confirm:'BIND', receive:'MAIL', ack:'MAIL'};

export function createSeat({nativeId, getAgent, pipe, makeMessage, isAllowed, now = Date.now}) {
  let delivery;
  let prepared;
  let claiming = false;
  let acting = false;
  let recording = false;
  let stopped = false;
  const fail = () => { throw new Error('dsh_post_scope_or_turn'); };

  function authorized(agent) {
    return !stopped && !pipe.closed && agent?.id === nativeId
      && getAgent() === agent && isAllowed(agent);
  }

  async function tool(operation, args, execution) {
    const agent = execution?.agent;
    if (!operationNames.includes(operation) || !authorized(agent)
        || execution.toolStep?.agent !== agent || execution.parent || agent.status !== 'running'
        || acting || claiming || recording) fail();
    execution.signal.throwIfAborted();
    acting = true;
    try {
      const ticket = deliveryVerb[operation] && delivery;
      if (deliveryVerb[operation] && (!ticket || ticket.kind !== deliveryVerb[operation]
          || ticket.ref !== args.ref || ticket.deadline <= now())) fail();
      if ((operation === 'send' && delivery) || (expectedVerb[operation] && prepared)) fail();
      const baseline = ticket?.baseline;
      const events = await snapshot(agent.session, baseline);
      const open = findOpenTurn(events);
      if (!open || !authorized(agent) || agent.status !== 'running') fail();
      if (ticket) {
        const check = inspect(events, ticket);
        if (check.state !== 'started' || check.turn !== open.turn) fail();
      }
      execution.signal.throwIfAborted();
      const minItem = agent.session.seq;
      const result = await pipe.invoke(operation, args);
      if (expectedVerb[operation] && result?.final !== undefined) {
        const final = typeof result.final === 'string' && finalPattern.exec(result.final);
        if (!final || final[1] !== expectedVerb[operation] || (operation === 'confirm' && final[2] !== args.ref)
            || typeof result.prepare_id !== 'string' || !reference.test(result.prepare_id)) fail();
        prepared = {
          ...ticket, ...open, baseline: baseline ?? open.baseline, id: result.prepare_id,
          final: result.final, minItem, deadline: now() + challengeLifetime,
        };
      }
      return result;
    } finally {
      acting = false;
    }
  }

  async function poll() {
    const agent = getAgent();
    if (!authorized(agent) || claiming || acting || recording) return;
    if (prepared && prepared.deadline <= now()) prepared = undefined;
    if (delivery && delivery.deadline <= now()) delivery = undefined;
    if (prepared) {
      recording = true;
      try {
        const evidence = inspect(await snapshot(agent.session, prepared.baseline), prepared);
        if (!authorized(agent)) return;
        if (evidence.state === 'started' || evidence.state === 'queued') return;
        const candidate = prepared;
        prepared = undefined;
        delivery = undefined;
        if (evidence.state !== 'verified') return;
        const params = {
          prepare_id: candidate.id,
          turn_id: nativeId + '/' + evidence.turn,
          item_id: nativeId + '/' + evidence.item,
          final:candidate.final};
        if (candidate.notice) params.notice = candidate.notice;
        const reply = await pipe.record(params);
        if (reply?.state !== 'evidence_recorded' || reply.proof_source !== 'native_gui') fail();
      } finally {
        recording = false;
      }
      return;
    }
    if (delivery) {
      if (agent.status === 'idle') {
        const observed = inspect(await snapshot(agent.session, delivery.baseline), delivery);
        if (observed.state === 'unverified') delivery = undefined;
      }
      return;
    }
    if (agent.status !== 'idle' || typeof agent.followup !== 'function') return;

    claiming = true;
    try {
      const next = await pipe.invoke('next', {});
      if (next?.state === 'empty') return;
      if (next?.state !== 'available') fail();
      const parsed = typeof next.notice === 'string' && noticePattern.exec(next.notice);
      if (!parsed || next.ref !== parsed[2]) fail();
      if (!authorized(agent) || agent.status !== 'idle') return;
      const baseline = agent.session?.seq;
      if (!Number.isSafeInteger(baseline) || baseline < 0) fail();
      const source = {kind:'hjpost-notice', form:'notice'};
      const message = makeMessage({content:[{type:'text', text:next.notice}], source});
      if (typeof message?.id !== 'string' || !message.id) fail();
      delivery = {
        kind:parsed[1], ref:parsed[2], notice:next.notice, messageId:message.id,
        baseline, deadline:now() + challengeLifetime,
      };
      agent.followup(message);
    } finally {
      claiming = false;
    }
  }

  return {tool, poll, close() { stopped = true; pipe.close(); }};
}
