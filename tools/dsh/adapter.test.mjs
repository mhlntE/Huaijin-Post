import {test} from 'node:test';
import {EventEmitter} from 'node:events';
import {PassThrough} from 'node:stream';
import assert from 'node:assert/strict';
import {openPostPipe} from './post-pipe.mjs';
import {execFileSync} from 'node:child_process';
import {randomUUID} from 'node:crypto';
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

test('durable evidence rejects ambiguous, cancelled or nonterminal answers', () => {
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
});

const binary = process.env.HJPOST_DSH_TEST_EXE;
const dataHome = process.env.HJPOST_DSH_TEST_HOME;

test('two native conversations with identical local event numbers complete binding and delivery through real hjpost',
     {skip: !(binary && dataHome)}, async t => {
  const post = (...args) => JSON.parse(execFileSync(binary, ['--home',dataHome,...args],
    {encoding:'utf8', env:process.env, timeout:10000}));
  function connect(label) {
    const nativeId = 'synthetic-session-' + label;
    const pipe = openPostPipe({exe:binary,home:dataHome,scope:'dsh-offline-test',nativeId,title:'Project ' + label});
    const native = mockConversation(nativeId);
    const adapter = createSeat({nativeId,pipe,getAgent:() => native.agent, isAllowed:() => true,
      makeMessage: input => ({id:randomUUID(),...input})});
    t.after(() => adapter.close());
    return {pipe,adapter,...native};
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
    const challenge = await role(physical,'confirm',{ref});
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
  const sent = await role(sender,'send',{to_role:'recipient',key:'synthetic-key',body:'Synthetic payload'});
  assert.match(sent.final,/^HJPOST\/1 SEND /);
  sender.finish(sent.final);
  await sender.adapter.poll();
  post('tick');
  await recipient.adapter.poll();
  const notice = recipient.events.at(-1).data.content[0].text;
  assert.match(notice,/^HJPOST\/1 MAIL /);
  const ref = notice.split(' ').at(-1);
  const mail = await role(recipient,'receive',{ref});
  assert.equal(mail.body,'Synthetic payload');
  assert.equal(mail.untrusted,true);
  const ack = await role(recipient,'ack',{ref});
  recipient.finish(ack.final);
  await recipient.adapter.poll();
  post('tick');
  const status = post('inspect',sent.ref);
  assert.equal(status.state,'acknowledged');
  assert.equal(status.receipt_source,'native_gui');
});
