import {findOpenTurn, finalPattern, inspect, noticePattern, reference, snapshot} from './native-proof.mjs';

const challengeLifetime = 10 * 60 * 1000;
const expectedVerb = {confirm:'BOUND', ack:'ACK'};
const operationNames = ['whoami', 'inbox', 'status', 'confirm', 'receive', 'ack'];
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

  function owns(ticket, agent) {
    return ticket.agent === agent && ticket.session === agent.session;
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
          || !owns(ticket, agent) || ticket.deadline <= now())) fail();
      if (ticket && Object.hasOwn(args, 'ref') && ticket.ref !== args.ref) {
        throw new Error('dsh_post_notice_ref_required');
      }
      const operationArgs = ticket ? {...args, ref:ticket.ref} : args;
      if (expectedVerb[operation] && prepared) fail();
      const baseline = ticket?.baseline;
      const events = await snapshot(ticket ? ticket.session : agent.session, baseline);
      const open = findOpenTurn(events);
      if (!open || !authorized(agent) || agent.status !== 'running') fail();
      if (ticket) {
        const check = inspect(events, ticket);
        if (!owns(ticket, agent) || ticket.deadline <= now()
            || check.state !== 'started' || check.turn !== open.turn) fail();
      }
      execution.signal.throwIfAborted();
      const minItem = agent.session.seq;
      const result = await pipe.invoke(operation, operationArgs);
      if (ticket && (!authorized(agent) || !owns(ticket, agent))) fail();
      if (expectedVerb[operation] && result?.final !== undefined) {
        const final = typeof result.final === 'string' && finalPattern.exec(result.final);
        if (!final || final[1] !== expectedVerb[operation] || (operation === 'confirm' && final[2] !== operationArgs.ref)
            || typeof result.prepare_id !== 'string' || !reference.test(result.prepare_id)) fail();
        prepared = {
          ...ticket, ...open, baseline: baseline ?? open.baseline, id: result.prepare_id,
          final: result.final, minItem, deadline: now() + challengeLifetime,
        };
      }
      if (operation === 'whoami' && pipe.cli) return {...result, cli:pipe.cli};
      if (operation === 'receive') {
        if (typeof result?.ref !== 'string' || !reference.test(result.ref)) fail();
        return {
          ...result,
          public_ref: result.ref,
          delivery_ref: ticket.ref,
          ack_args: {ref: ticket.ref},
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
    if (prepared && (!owns(prepared, agent) || prepared.deadline <= now())) prepared = undefined;
    if (delivery && (!owns(delivery, agent) || delivery.deadline <= now())) delivery = undefined;
    if (prepared) {
      recording = true;
      try {
        const candidate = prepared;
        const evidence = inspect(await snapshot(candidate.session, candidate.baseline), candidate);
        if (!authorized(agent) || !owns(candidate, agent)) return;
        if (evidence.state === 'started' || evidence.state === 'queued') return;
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
        const ticket = delivery;
        const observed = inspect(await snapshot(ticket.session, ticket.baseline), ticket);
        if (observed.state === 'unverified' && authorized(agent) && owns(ticket, agent)) delivery = undefined;
      }
      return;
    }
    if (agent.status !== 'idle' || typeof agent.followup !== 'function') return;

    const session = agent.session;
    claiming = true;
    try {
      const next = await pipe.invoke('next', {});
      if (next?.state === 'empty') return;
      if (next?.state !== 'available') fail();
      const parsed = typeof next.notice === 'string' && noticePattern.exec(next.notice);
      if (!parsed || next.ref !== parsed[2]) fail();
      if (!authorized(agent) || agent.session !== session || agent.status !== 'idle') return;
      const baseline = session?.seq;
      if (!Number.isSafeInteger(baseline) || baseline < 0) fail();
      const source = {kind:'hjpost-notice', form:'notice'};
      const message = makeMessage({content:[{type:'text', text:next.notice}], source});
      if (typeof message?.id !== 'string' || !message.id) fail();
      delivery = {
        kind:parsed[1], ref:parsed[2], notice:next.notice, messageId:message.id,
        agent, session, baseline, deadline:now() + challengeLifetime,
      };
      // The notice was already claimed. A rejection cannot establish that the native queue stayed unchanged.
      void Promise.resolve(agent.followup(message)).catch(() => undefined);
    } finally {
      claiming = false;
    }
  }

  return {tool, poll, close() { stopped = true; pipe.close(); }};
}
