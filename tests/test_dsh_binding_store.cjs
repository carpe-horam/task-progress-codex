'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {mkdtemp, readFile, writeFile, rm} = require('node:fs/promises');
const {tmpdir} = require('node:os');
const {join, resolve} = require('node:path');
const {once} = require('node:events');
const helper = resolve(__dirname, '../plugins/task-progress/dsh/lib/binding_store.py');
function call(file, operations = []) {
  return new Promise((resolve, reject) => {
    const child = spawn('python3', [helper], {stdio:['pipe','pipe','pipe']});
    let out='', error='';
    child.stdout.on('data', x=>out+=x); child.stderr.on('data', x=>error+=x);
    child.on('error', reject); child.on('close', code => code ? reject(new Error(error)) : resolve(JSON.parse(out)));
    child.stdin.end(JSON.stringify({file, operations}));
  });
}
function migrate(file) {
 return new Promise((resolve,reject)=>{
  const child=spawn('python3',[helper,'--migrate-legacy','--file',file,'--old-writers-stopped']);let out='',error='';
  child.stdout.on('data',x=>out+=x);child.stderr.on('data',x=>error+=x);child.on('error',reject);
  child.on('close',code=>code?reject(new Error(error)):resolve(JSON.parse(out)));
 });
}
(async () => {
 const dir=await mkdtemp(join(tmpdir(),'dsh-binding-test-')); const file=join(dir,'bindings.json');
 try {
  const legacy='aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee';
  await writeFile(file,JSON.stringify({bindings:{legacy},verified:{legacy},last:legacy}));
  await assert.rejects(call(file),/offline migration/);
  assert.equal(JSON.parse(await readFile(file,'utf8')).bindings.legacy,legacy);
  assert.equal((await migrate(file)).migrated,true);
  const ids=Array.from({length:24},(_,i)=>`00000000-0000-4000-8000-${String(i).padStart(12,'0')}`);
  await Promise.all(ids.map((task,i)=>call(file,[{id:`writer-${i}`,kind:'remember',host:`host-${i}`,task,verified:true}])));
  let data=await call(file);
  assert.equal(Object.keys(data.bindings).length,25);
  assert.equal(Object.keys(data.verified).length,25);
  assert.deepEqual(data.verified.legacy,[legacy]);
  for(let i=0;i<ids.length;i++) assert.deepEqual(data.verified[`host-${i}`],[ids[i]]);
  await Promise.all(ids.map((task,i)=>call(file,[{id:`same-host-${i}`,kind:'remember',host:'shared',task,verified:true}])));
  data=await call(file); assert.deepEqual(new Set(data.verified.shared),new Set(ids));
  const other='bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb';
  await call(file,[{id:'second',kind:'remember',host:'host-0',task:other,verified:true}]);
  data=await call(file); assert.deepEqual(new Set(data.verified['host-0']),new Set([ids[0],other]));
  // A committed operation replayed after another writer must not reset the latest pointer.
  await call(file,[{id:'writer-0',kind:'remember',host:'host-0',task:ids[0],verified:true}]);
  data=await call(file); assert.equal(data.bindings['host-0'],other);
  await call(file,[{id:'clear',kind:'forget',task:ids[0]}]);
  await call(file,[{id:'late-new-op',kind:'remember',host:'host-0',task:ids[0],verified:true}]);
  data=await call(file); assert.deepEqual(data.verified['host-0'],[other]);
  // A late legacy writer must block reads and writes rather than silently lose data.
  const late='dddddddd-dddd-4ddd-8ddd-dddddddddddd';
  await writeFile(file,JSON.stringify({bindings:{legacy,late},verified:{legacy,late},last:legacy}));
  await assert.rejects(call(file),/offline migration/);
  await migrate(file); data=await call(file);assert.equal(data.bindings.late,late);
  // A conflicting legacy rewrite is never resolved by guessing which task is newer.
  await writeFile(file,JSON.stringify({bindings:{legacy:late},verified:{},last:late}));
  await assert.rejects(migrate(file),/Conflicting host binding/);
  await writeFile(file,JSON.stringify({bindings:{legacy,late},verified:{legacy,late},last:legacy}));
  data=await call(file);assert.equal(data.bindings.legacy,legacy);
  // A new store also detects a legacy writer that appears after initialization.
  // A database written by an older candidate without a fence marker is not trusted.
  const preFence=join(dir,'pre-fence.json');
  await writeFile(preFence,JSON.stringify({bindings:{legacy},verified:{legacy}}));
  const oldDb=spawn('python3',['-c',"import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)'); c.execute(\"INSERT INTO meta VALUES ('migrated','1')\"); c.commit()",preFence+'.sqlite3']);
  assert.equal((await once(oldDb,'close'))[0],0);
  await assert.rejects(call(preFence),/offline migration/); await migrate(preFence);
  assert.equal((await call(preFence)).bindings.legacy,legacy);
  // A previously initialized database is not fresh just because JSON vanished.
  const missing=join(dir,'missing-legacy.json');
  const missingDb=spawn('python3',['-c',"import sqlite3,sys; c=sqlite3.connect(sys.argv[1]); c.execute('CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)'); c.execute(\"INSERT INTO meta VALUES ('migrated','1')\"); c.execute('CREATE TABLE bindings (host TEXT PRIMARY KEY, task TEXT NOT NULL)'); c.execute('INSERT INTO bindings VALUES (?, ?)', ('prior',sys.argv[2])); c.commit()",missing+'.sqlite3',legacy]);
  await new Promise((resolve,reject)=>missingDb.on('exit',code=>code===0?resolve():reject(new Error('fixture failed'))));
  await assert.rejects(call(missing),/restore the original JSON from backup/);
  await assert.rejects(call(missing,[{id:'missing-op',kind:'remember',host:'new',task:legacy}]),/restore the original JSON from backup/);
  await writeFile(missing,JSON.stringify({bindings:{legacy},verified:{legacy}}));
  await migrate(missing);data=await call(missing);assert.equal(data.bindings.prior,legacy);assert.equal(data.bindings.legacy,legacy);
  const fresh=join(dir,'fresh.json');
  await Promise.all(ids.map((task,i)=>call(fresh,[{id:`fresh-${i}`,kind:'remember',host:`fresh-${i}`,task,verified:true}])));
  assert.equal(Object.keys((await call(fresh)).bindings).length,ids.length);
  await writeFile(fresh,JSON.stringify({bindings:{late},verified:{late}}));
  await assert.rejects(call(fresh),/offline migration/); await migrate(fresh);
  assert.equal((await call(fresh)).bindings.late,late);
  // A killed writer's uncommitted mutation must roll back and release its lock.
  const code=`import sqlite3,sys,time\nc=sqlite3.connect(sys.argv[1],isolation_level=None)\nc.execute('BEGIN IMMEDIATE')\nc.execute("INSERT INTO verified VALUES ('crash','cccccccc-cccc-4ccc-8ccc-cccccccccccc')")\nprint('locked',flush=True)\ntime.sleep(30)`;
  const child=spawn('python3',['-u','-c',code,file+'.sqlite3'],{stdio:['ignore','pipe','pipe']});
  await once(child.stdout,'data'); child.kill('SIGKILL'); await once(child,'close');
  data=await call(file); assert.equal(data.verified.crash,undefined);
  // Invalid legacy data fails closed; repairing it allows the same operation to retry.
  const corrupt=join(dir,'corrupt.json');await writeFile(corrupt,'{bad');
  const op={id:'repair',kind:'remember',host:'recovered',task:other,verified:true};
  await assert.rejects(call(corrupt,[op]));await writeFile(corrupt,'{}');await migrate(corrupt);
  data=await call(corrupt,[op]);assert.deepEqual(data.verified.recovered,[other]);
  console.log('DSH binding store: 24 processes, migration gate, late writes, replay, tombstones, crash rollback and retry passed');
 } finally {await rm(dir,{recursive:true,force:true})}
})().catch(error=>{console.error(error);process.exitCode=1});
