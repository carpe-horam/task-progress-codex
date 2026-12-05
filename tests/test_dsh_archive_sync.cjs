const assert = require('node:assert/strict');
const {pathToFileURL} = require('node:url');
const path = require('node:path');
(async () => {
  const {startArchiveSync} = await import(pathToFileURL(path.resolve(__dirname, '../plugins/task-progress/dsh/lib/archive-sync.js')));
  let listener, cleanup, calls = [];
  const registry = {archivedSessionIds:['archived']};
  const ctx = {get:name => name === 'workspaceRegistry' ? registry : undefined,
    on:(name, fn) => {assert.equal(name,'workspace/session-archived');listener=fn},
    effect:fn => {cleanup=fn()}};
  const bridge = {raw:{request:async request => {calls.push(request)}}};
  const bindings = new Map([['archived',new Set(['task-a','task-d'])],['later',new Set(['task-b'])]]);
  const sync = startArchiveSync(ctx,bridge,bindings);
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls.map(x=>x.params),[{session_id:'task-a',host_session_id:'archived'},{session_id:'task-d',host_session_id:'archived'}]);
  listener({sessionId:'later'});
  listener({sessionId:'unknown'});
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(calls[2].params,{session_id:'task-b',host_session_id:'later'});
  assert.equal(calls.length,3);
  bindings.set('late-binding',new Set(['task-c']));registry.archivedSessionIds=['late-binding'];
  sync.reconcile();await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls[3].params.session_id,'task-c');
  let release; bridge.raw.request = () => new Promise(resolve => { release=resolve });
  assert.equal(listener({sessionId:'later'}), undefined, 'host archive listener must not wait for network I/O');
  await new Promise(resolve => setImmediate(resolve));
  release(); await new Promise(resolve => setImmediate(resolve)); cleanup();
  console.log('DeepSeek archive event and reconciliation fixture passed');
})().catch(error=>{console.error(error);process.exitCode=1});
