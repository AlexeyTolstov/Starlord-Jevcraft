'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const { Starlord, checked, choice } = require('../src/typesafe');
const { decideTree, all, question } = require('../src/decisions');
const { leanRequest } = require('../src/decisions/lean');
const { planCatalog } = require('../src/knowledge');
const { nextGoal } = require('../src/mission');
const { cases } = require('../demo');
const registry = require('minecraft-data')('1.20.1');

test('registry and Minecraft protocol',()=>{
  assert.equal(registry.version.version,763);
  assert.deepEqual(['choice','noul','score'].map(p=>all().filter(q=>q.primitive===p).length),[125,6,2]);
  assert.equal(registry.supportFeature('newPlayerInputPacket'),false);
});
for (const wood of ['oak_log','birch_log']) test('stone pickaxe from '+wood,()=>{
  const plan=planCatalog(registry,'stone_pickaxe',1,{},{nearby:[wood,'stone']});
  assert.equal(plan[0].block,wood);
  assert.equal(plan.at(-1).item,'stone_pickaxe');
  assert.ok(plan.some(s=>s.item==='crafting_table'));
  assert.ok(plan.some(s=>s.item==='wooden_pickaxe'));
  assert.ok(plan.some(s=>s.block==='stone'));
});
test('resume the same goal after death, never switch worlds by goal',()=>{
  const bot={username:'Starlord',inventory:{items:()=>[]}};
  const goal=nextGoal('stone',null,bot);
  assert.equal(goal.item,'stone_pickaxe');
  assert.equal(goal.deliver,false);
  goal.status='recovering';
  assert.equal(nextGoal('stone',goal,bot),goal);
  assert.equal(nextGoal('full',goal,bot).kind,'win');
  goal.status='complete';
  assert.notEqual(nextGoal('stone',goal,bot),goal);
  assert.throws(()=>nextGoal('invalid',null,bot));
});
test('reject invalid distributions, preserve maximum and typed answers',()=>{
  const questions={a:choice('pick',{a:'first',b:'second'}),n:{type:'noul'},s:{type:'score',criteria:['low','high']}};
  const answers={a:{type:'choice',choice:'a',probabilities:{a:.1,b:.9},confidence:.7},
    n:{type:'noul',noul:.9},s:{type:'score',score:.4,probabilities:{0:.6,1:.4},confidence:.1}};
  assert.equal(checked({answers},questions).answers.a.choice,'b');
  for(const bad of [{a:{...answers.a,choice:'unlisted'}},{a:{...answers.a,probabilities:{a:.1,b:.2}}},
    {n:{type:'noul',noul:2}},{s:{...answers.s,score:Infinity}},{a:null}])
    assert.throws(()=>checked({answers:{...answers,...bad}},questions),{name:'BadAnswer'});
});
test('loopback endpoint, no remote credentials, cancellation and limit',async t=>{
  const q = {state:{health:20},questions:{a:choice('pick',{x:'one',y:'two'})}};
  let limited=false;
  const client=new Starlord({limit:1,onLimit:()=>{limited=true;}});
  const send=t.mock.method(global,'fetch',async(url,request)=>{
    assert.equal(url,'http://127.0.0.1:8000/v1/systemone');
    assert.equal(request.headers.Authorization,undefined);
    assert.deepEqual(JSON.parse(request.body).questions,q.questions);
    return Response.json({answers:{a:{type:'choice',choice:'x',confidence:.5,probabilities:{x:.8,y:.2}}}});
  });
  await assert.rejects(client.systemOne({...q,signal:AbortSignal.abort()}),{name:'AbortError'});
  await client.systemOne(q);
  await assert.rejects(client.systemOne(q),{name:'Cancelled'});
  assert.equal(send.mock.calls.length,1);
  assert.ok(limited);
});
test('nested options in a single batch, stale state discards action',async()=>{
  let sends=0;
  const client={async systemOne({questions}){
    sends++;
    assert.deepEqual(Object.keys(questions),['branch_0','branch_1']);
    return {answers:{branch_0:{choice:'work'},branch_1:{choice:'oak'}}};
  }};
  const tree={rest:{description:'wait'},work:{description:'mine',children:{birch:{description:'birch'},oak:{description:'oak'}}}};
  const result=await decideTree(client,{tree,state:{}});
  assert.deepEqual(result.path,['work','oak']);
  assert.equal(sends,1);
  assert.equal((await decideTree(client,{tree,state:{},isFresh:()=>false})).stale,true);
});
for (const c of cases()) test('recorded tree • '+c.name,async()=>{
  assert.ok(question(c.question));
  const client={async systemOne(request){
    const {questions}=leanRequest(request);
    const answers={};
    for(const [id,q] of Object.entries(questions)){
      const keys=Object.keys(q.criteria);
      assert.ok(keys.length>1 && keys.length<=512);
      answers[id]={type:q.type,choice:keys[0],confidence:1,probabilities:Object.fromEntries(keys.map((k,i)=>[k,Number(i===0)]))};
    }
    return checked({answers},questions);
  }};
  const result=await decideTree(client,{tree:c.tree,state:c.state});
  assert.ok(Object.hasOwn(c.tree,result.path[0]));
  assert.ok(result.action);
});
