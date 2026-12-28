import {test} from 'node:test';
import {registerHooks} from 'node:module';
import {EventEmitter} from 'node:events';
import {PassThrough} from 'node:stream';
import assert from 'node:assert/strict';
import {openPostPipe} from './post-pipe.mjs';
import {execFileSync} from 'node:child_process';
import {randomBytes, randomUUID} from 'node:crypto';
import {resolve} from 'node:path';
import {createSeat} from './seat.mjs';
import {inspect} from './native-proof.mjs';

const nativeField = 'native_id';

function fixture() {
  const child = new EventEmitter();
  child.stdin = new PassThrough();
  child.stdout = new PassThrough();
  child.stderr = new PassThrough();
  child.kill = () => { child.killed = true; };
  const requests = [];
  let input = '';
  child.stdin.on('data', buffer => {
    input += buffer;
    for (let i = input.indexOf('\n'); i !== -1; i = input.indexOf('\n')) {
      requests.push(JSON.parse(input.slice(0,i)));
      input = input.slice(i+1);
    }
  });
  const write = value => child.stdout.write(JSON.stringify(value) + '\n');
  const nativeId = randomUUID();
  const exeName = process.platform === 'win32' ? 'hjpost.exe' : 'hjpost';
  const args = {exe:resolve('synthetic',exeName), home:resolve('synthetic','main'),
    scope:'synthetic', nativeId, title:'Synthetic A'};
  const pipe = openPostPipe(args, (_exe, argv, options) => {
    assert.deepEqual(argv, ['--home',args.home,'--operator','gui','dsh-desktop',
      args.title,args.scope,args.nativeId]);
    assert.equal(options.shell, false);
    return child;
  });
  const ready = () => write({jsonrpc:'2.0',method:'gui/ready',
    params:{thread_id:'synthetic-thread-a',platform:'dsh-desktop',kind:'gui',proof_source:'native_gui'}});
  return {pipe,child,requests,write,ready,nativeId};
}

test('one pipe owns one immutable native id; split lines and matching ids are accepted', async () => {
  const {pipe, child, requests, write, ready, nativeId} = fixture();
  ready();
  await pipe.ready;
  const next = pipe.invoke('next', {});
  await Promise.resolve();
  assert.deepEqual(requests[0], {jsonrpc:'2.0',id:1,method:'gui/invoke',
    params:{[nativeField]:nativeId,operation:'next',args:{}}});
  child.stdout.write('{"jsonrpc":"2.0","id":1,');
  child.stdout.write('"result":{"state":"empty"}}\n');
  assert.deepEqual(await next, {state:'empty'});
  const recorded = pipe.record({prepare_id:'fixture',turn_id:'3',item_id:'12',final:'fixture'});
  await Promise.resolve();
  assert.equal(requests[1].params[nativeField], nativeId);
  write({jsonrpc:'2.0',id:2,result:{state:'evidence_recorded',proof_source:'native_gui'}});
  assert.equal((await recorded).state, 'evidence_recorded');
  pipe.close();
});

test('unexpected response, endpoint substitution or oversized frame closes the connection', async () => {
  for (const malformed of ['{"jsonrpc":"2.0","id":2,"result":{}}\n', 'x'.repeat(600001)]) {
    const {pipe,child,ready} = fixture();
    ready();
    await pipe.ready;
    const next = pipe.invoke('next', {});
    await Promise.resolve();
    child.stdout.write(malformed);
    await assert.rejects(next, /dsh_post_/);
    assert.equal(child.killed, true);
  }
  const {pipe, ready} = fixture();
  ready();
  await pipe.ready;
  await assert.rejects(pipe.record({[nativeField]:randomUUID()}), /dsh_post_/);
  pipe.close();
});


function mockConversation(id) {
  const events = [];
  const add = (type, data) => events.push({type, data, seq:events.length});
  const session = {
    get seq() { return events.length; },
    readEvents:async (from, until) => events.slice(from, until),
  };
  let turn = 0;
  const agent = {
    id, session, status:'idle',
    followup(message) {
      assert.equal(this.status, 'idle');
      this.status = 'running';
      add('turn/start', {turn:++turn});
      add('user/message', message);
    },
  };
  const execution = {agent, toolStep:{agent}, signal:new AbortController().signal};
  function finish(final, kind='completed') {
    add('assistant/message',{turn, interrupted:false, message:{content:[{type:'text',text:final}]}});
    add('turn/end',{turn, reason:{kind}});
    agent.status = 'idle';
  }
  return {agent, events, execution, finish};
}

test('durable evidence rejects ambiguous, cancelled or nonterminal answers', async () => {
  const seat = mockConversation('synthetic-seat');
  const ticket = {notice:'fixture notice', messageId:'fixture-provider-message', final:'fixture final'};
  seat.agent.followup({id:ticket.messageId, source:{kind:'hjpost-notice'},
    content:[{type:'text',text:ticket.notice}]});
  assert.equal(inspect(seat.events,ticket).state,'started');
  seat.finish(ticket.final,'aborted');
  assert.equal(inspect(seat.events,ticket).state,'unverified');
  const altered=structuredClone(seat.events);
  altered.at(-1).data.reason.kind='completed';
  assert.deepEqual(inspect(altered,ticket),{state:'verified',turn:'1',item:'2'});
  const context = {seq: 2, type:'user/message',data:{id:'official-context',source:{kind:'runtime-context'}}};
  const mode = {seq: 3, type:'user/message',data:{id:'official-mode',source:{kind:'ptc-mode'}}};
  const catalog = {type:'user/message',data:{source:{kind:'skill-catalog'}}};
  const clock = {type:'user/message',data:{source:{kind:'time-context'}}};
  assert.equal(inspect([...altered.slice(0,2),context,mode,catalog,clock,...altered.slice(2)],ticket).state,'verified');
  assert.equal(inspect(altered,{...ticket,minItem:3}).state,'unverified');
  const spoof = structuredClone(altered);
  spoof[1].data.source.kind='human';
  assert.notEqual(inspect(spoof,ticket).state,'verified');
  const foreign = {seq: 2, type:'user/message',data:{id:'unrelated-message'}};
  assert.equal(inspect([...altered.slice(0,2),foreign,...altered.slice(2)],ticket).state,'unverified');
  const repeated = structuredClone(altered);
  repeated[2].data.message.content.push({type:'text',text:'duplicate final'});
  assert.equal(inspect(repeated,ticket).state,'unverified');
  await exerciseUncertainNativeFollowup();
});

async function exerciseUncertainNativeFollowup() {
  for (const mode of ['synchronous','thenable','promise']) {
    const nativeId = randomUUID();
    const original = mockConversation(nativeId);
    const ref = randomBytes(16).toString('hex');
    const invoked = [];
    let offers = 0;
    let wakeAttempts = 0;
    let settled = false;
    let timestamp = 0;
    const pipe = {
      closed:false,
      async invoke(operation) {
        invoked.push(operation);
        assert.equal(operation,'next');
        return ++offers === 1 ? {state:'available',ref,notice:'HJPOST/1 MAIL '+ref} : {state:'empty'};
      },
      async record() { assert.fail('unconsumed notice produced a receipt'); },
    };
    const adapter = createSeat({nativeId,pipe,getAgent:() => original.agent,isAllowed:() => true,
      now:() => timestamp,makeMessage:input => ({id:randomUUID(),...input})});
    original.agent.followup = () => {
      wakeAttempts++;
      original.agent.status = 'running';
      original.events.push({seq:0,type:'turn/start',data:{turn:1}});
      if (mode === 'synchronous') throw new Error('synthetic followup error');
      if (mode === 'promise') {
        return new Promise((_,reject) => setImmediate(() => {
          settled = true;
          reject(new Error('synthetic rejected native followup'));
        }));
      }
      return {then(_accept,reject) {
        settled = true;
        reject(new Error('synthetic rejected native followup'));
      }};
    };
    if (mode === 'synchronous') await assert.rejects(adapter.poll(), /synthetic followup error/);
    else {
      await adapter.poll();
      await new Promise(resolve => setImmediate(resolve));
      assert.equal(settled,true,'rejected native followup needs an observer');
    }
    await assert.rejects(adapter.tool('ack',{},original.execution), /dsh_post_scope_or_turn/);
    await adapter.poll();
    original.events.push({seq:1,type:'turn/end',data:{turn:1,reason:{kind:'error'}}});
    original.agent.status = 'idle';
    await adapter.poll();
    await adapter.poll();
    assert.deepEqual(invoked,['next'],'queued native notice must retain the original attempt');
    timestamp = 11*60*1000;
    await adapter.poll();
    assert.equal(wakeAttempts,1,'expiry must not repeat the original native followup');
    assert.deepEqual(invoked,['next','next'],'the original product claim is never offered again');
  }
}

const binary = process.env.HJPOST_DSH_TEST_EXE;
const dataHome = process.env.HJPOST_DSH_TEST_HOME;

test('two native conversations with identical local event numbers complete binding and delivery through real hjpost',
     {skip: !(binary && dataHome)}, async t => {
  const post = (...args) => JSON.parse(execFileSync(binary, ['--home',dataHome,...args],
    {encoding:'utf8', env:process.env, timeout:10000}));
  function connect(label) {
    const nativeId = 'synthetic-session-' + label;
    const seatFile = resolve(dataHome, label + '.seat');
    const pipe = openPostPipe({exe:binary,home:dataHome,scope:'dsh-offline-test',nativeId,title:'Project ' + label,seatFile});
    const native = mockConversation(nativeId);
    let timestamp = Date.now();
    const adapter = createSeat({nativeId,pipe,getAgent:() => native.agent, isAllowed:() => true,
      now:() => timestamp,makeMessage: input => ({id:randomUUID(),...input})});
    t.after(() => adapter.close());
    return {pipe,adapter,seatFile,...native,expireDelivery:() => {timestamp+=11*60*1000;}};
  }
  const sender = connect('sender');
  const recipient = connect('recipient');
  const [first, second] = await Promise.all([sender.pipe.ready,recipient.pipe.ready]);
  assert.notEqual(first.thread_id,second.thread_id);
  assert.equal(post('discover').count,2);
  function role(seat, operation, args) {
    return seat.adapter.tool(operation,args,seat.execution);
  }
  async function bind(physical, identity, name, roleThread) {
    post('appoint',name,identity,roleThread);
    post('tick');
    await physical.adapter.poll();
    const raw = physical.events[1].data.content[0].text;
    assert.match(raw,/^HJPOST\/1 BIND [0-9a-f]{32}$/);
    const ref = raw.split(' ').at(-1);
    const mismatched = physical === sender ? recipient : sender;
    await assert.rejects(physical.adapter.tool('confirm',{ref},mismatched.execution), /dsh_post_scope_or_turn/);
    const challenge = await role(physical,'confirm',physical === sender ? {ref} : {});
    assert.match(challenge.final,/^HJPOST\/1 BOUND /);
    physical.finish(challenge.final);
    await physical.adapter.poll();
    post('tick');
    assert.equal((await physical.pipe.invoke('whoami',{})).role,name);
  }
  await bind(sender,'synthetic-first','sender',first.thread_id);
  assert.equal(recipient.events.length,0);
  await bind(recipient,'synthetic-second','recipient',second.thread_id);
  assert.equal(sender.events[2].seq,recipient.events[2].seq);
  assert.equal(sender.events[2].data.turn,recipient.events[2].data.turn);

  sender.agent.followup({id:randomUUID(),source:{kind:'human'},content:[{type:'text',text:'Synthetic send request'}]});
  await assert.rejects(role(sender,'send',{to_role:'recipient',key:'synthetic-key',body:'Synthetic payload'}),
    /dsh_post_scope_or_turn/);
  const identity = await role(sender,'whoami',{});
  assert.equal(identity.cli.seat_file,sender.seatFile);
  const send = (key, body) => JSON.parse(execFileSync(identity.cli.executable,['send','recipient',key,body],
    {encoding:'utf8',env:{...process.env,HJPOST_HOME:identity.cli.home,HJPOST_SEAT_FILE:identity.cli.seat_file},timeout:10000}));
  const sent = send('synthetic-key','Synthetic payload');
  assert.equal(sent.evidence,'cli_action');
  assert.equal(sent.final,undefined);
  sender.finish('Sent');
  await sender.adapter.poll();
  post('tick');
  await recipient.adapter.poll();
  const notice = recipient.events.at(-1).data.content[0].text;
  assert.match(notice,/^HJPOST\/1 MAIL /);
  const ref = notice.split(' ').at(-1);
  const mail = await role(recipient,'receive',{});
  assert.equal(mail.body,'Synthetic payload');
  assert.equal(mail.untrusted,true);
  assert.equal(mail.ref,sent.ref);
  assert.equal(mail.public_ref,sent.ref);
  assert.notEqual(mail.public_ref,ref);
  assert.equal(mail.delivery_ref,ref);
  assert.deepEqual(mail.ack_args,{ref});
  assert.equal(mail.receipt_code,undefined);
  await assert.rejects(role(recipient,'ack',{ref:mail.public_ref}), /dsh_post_notice_ref_required/);
  const ack = await role(recipient,'ack',{});
  recipient.finish(ack.final);
  await recipient.adapter.poll();
  post('tick');
  const status = post('inspect',sent.ref);
  assert.equal(status.state,'acknowledged');
  assert.equal(status.receipt_source,'native_gui');
  assert.equal(status.send_source,'cli_action');

  const queued = send('synthetic-pending-key','Synthetic pending payload');
  post('tick');
  let attempts = 0;
  recipient.agent.followup = () => {
    attempts++;
    const turn = recipient.events.at(-1).data.turn + 1;
    recipient.events.push({seq:recipient.events.length,type:'turn/start',data:{turn}});
    recipient.events.push({seq:recipient.events.length,type:'turn/end',data:{turn,reason:{kind:'error'}}});
    throw new Error('synthetic native setup failed before input consumption');
  };
  await assert.rejects(recipient.adapter.poll(), /native setup failed/);
  await recipient.adapter.poll();
  recipient.expireDelivery();
  post('tick');
  await recipient.adapter.poll();
  assert.equal(attempts,1);
  assert.deepEqual(await recipient.pipe.invoke('next',{}),{state:'empty'});
  assert.equal(post('inspect',queued.ref).state,'ready');
});

test('omitted notice reference remains bound to the unique current native turn and seat', async () => {
  async function fixture() {
    const nativeId = randomUUID();
    const native = mockConversation(nativeId);
    const ref = randomBytes(16).toString('hex');
    const notice = 'HJPOST/1 MAIL ' + ref;
    let timestamp = 0;
    const sent = [];
    const recorded = [];
    const publicRef = randomBytes(16).toString('hex');
    const final = 'HJPOST/1 ACK '+publicRef+' '+randomBytes(16).toString('hex');
    let active = native.agent;
    let claims = 0;
    const pipe = {
      closed:false,
      invoke:async (operation, args) => {
        if (operation === 'next') return ++claims === 1 ? {state:'available',ref,notice} : {state:'empty'};
        sent.push({operation,args});
        if (operation === 'ack') return {final,prepare_id:randomBytes(16).toString('hex')};
        return {ref:publicRef,body:'Fixture',untrusted:true};
      },
      async record(evidence) {
        recorded.push(evidence);
        return {state:'evidence_recorded',proof_source:'native_gui'};
      },
    };
    const adapter = createSeat({
      nativeId, pipe, getAgent:() => active,
      isAllowed:() => true, now:() => timestamp,
      makeMessage:input => ({id:randomUUID(),...input}),
    });
    await adapter.poll();
    function addUser(source, text) {
      native.events.push({type:'user/message',seq:native.events.length,
        data:{id:randomUUID(),source:{kind:source},content:[{type:'text',text}]}});
    }
    function replacement() {
      active = {...native.agent};
      return {...native.execution,agent:active,toolStep:{agent:active}};
    }
    return {native,ref,adapter,sent,recorded,addUser,replacement,expire:() => {timestamp=11*60*1000;}};
  }

  const live=await fixture();
  const result=await live.adapter.tool('receive',{},live.native.execution);
  assert.equal(result.delivery_ref,live.ref);
  assert.deepEqual(live.sent,[{operation:'receive',args:{ref:live.ref}}]);
  await live.adapter.tool('receive',{ref:live.ref},live.native.execution);
  assert.equal(live.sent.length,2);

  for (const invalid of ['wrong','expired','cross-seat','foreign-input','two-notices','previous-turn']) {
    const trial=await fixture();
    let execution=trial.native.execution;
    let args={};
    if (invalid==='wrong') args={ref:randomBytes(16).toString('hex')};
    if (invalid==='expired') trial.expire();
    if (invalid==='cross-seat') execution=mockConversation(randomUUID()).execution;
    if (invalid==='foreign-input') trial.addUser('user','An unrelated user message');
    if (invalid==='two-notices') trial.addUser('hjpost-notice','HJPOST/1 MAIL '+randomBytes(16).toString('hex'));
    if (invalid==='previous-turn') {
      trial.native.finish('An unrelated reply');
      trial.native.agent.followup({id:randomUUID(),source:{kind:'user'},content:[{type:'text',text:'New turn'}]});
    }
    await assert.rejects(trial.adapter.tool('receive',args,execution), /dsh_post_/, invalid);
    assert.deepEqual(trial.sent,[],invalid);
  }

  const replaced = await fixture();
  const replacement = replaced.replacement();
  await assert.rejects(replaced.adapter.tool('receive',{},replacement), /dsh_post_scope_or_turn/);
  assert.deepEqual(replaced.sent,[]);

  const prepared = await fixture();
  await prepared.adapter.tool('receive',{},prepared.native.execution);
  const acknowledgment = await prepared.adapter.tool('ack',{},prepared.native.execution);
  prepared.native.finish(acknowledgment.final);
  prepared.replacement();
  await prepared.adapter.poll();
  assert.deepEqual(prepared.recorded,[],'a replacement Agent cannot commit the original native proof');
});

test('plugin declares optional references in the schema form accepted by DSH', async () => {
  const imports = new Map([
    ['@deepseek-ai/dsh-llm', 'export const createUserMessage = value => value;'],
    ['@deepseek-ai/dsh-tools', `export function defineTool(tool) {
      for (const [key, parameter] of Object.entries(tool.parameters)) {
        if (Object.hasOwn(parameter, 'required') && parameter.required !== true) {
          throw new Error('parameters.' + key + '.required must be true when present');
        }
      }
      return tool;
    }`],
  ]);
  const hook = registerHooks({resolve(specifier, context, nextResolve) {
    if (!imports.has(specifier)) return nextResolve(specifier, context);
    return {url:'data:text/javascript,' + encodeURIComponent(imports.get(specifier)), shortCircuit:true};
  }});
  try {
    const {apply} = await import('./index.mjs');
    const declarations = new Map();
    const ctx = {
      tools:{register(tool) { declarations.set(tool.name, tool.parameters); }},
      effect() {},
    };
    // Registration precedes connection. Exercise it without opening a shell or touching a mailbox.
    apply(ctx, {seats:[{nativeId:randomUUID()}]});
    assert.equal(declarations.size, 6);
    assert.equal(declarations.has('hjpost_send'), false);
    for (const operation of ['hjpost_confirm', 'hjpost_receive', 'hjpost_ack']) {
      const ref = declarations.get(operation).ref;
      assert.equal(ref.type, 'string');
      assert.equal(Object.hasOwn(ref, 'required'), false);
    }
    assert.equal(declarations.get('hjpost_status').ref.required, true);
  } finally {
    hook.deregister();
  }
});
