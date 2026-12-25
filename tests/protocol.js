'use strict';
// Local fixture only. No Java, authentication, disk worlds or commands.
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const { once } = require('node:events');
const protocol = require('minecraft-protocol');
const { createSession } = require('../src/session');
const { Starlord } = require('../src/typesafe');
const { Vec3 } = require('vec3');
const version = '26.1', host = '127.0.0.1';
const data = require('minecraft-data')(version);
const Chunk = require('prismarine-chunk')(version);
const username = process.env.BOT_NAME || 'Starlord';
const ready = process.argv[2] === 'ready';
const real = process.argv[2] === 'model';
const runs = path.join(__dirname, '..', 'runs');
fs.mkdirSync(runs, {recursive:true});
const stateDirectory = fs.mkdtempSync(path.join(runs,'fixture-'));
const server = protocol.createServer({host, port:0,version,'online-mode':false});
const timeout = setTimeout(()=> { console.error('Protocol fixture timed out'); process.exit(1); },real ? 180000 : 15000);
let session, calls = 0;
const result = Promise.withResolvers();
server.on('playerJoin', client=>{
  assert.equal(client.socket.remoteAddress, host);
  assert.equal(client.username, username);
  client.on('error',result.reject);
  client.write('login',{...data.loginPacket,entityId:client.id,isHardcore:false,
    maxPlayers:1,viewDistance:3,simulationDistance:3,enableRespawnScreen:true,
    worldState:{...data.loginPacket.worldState,gamemode:'survival',isFlat:true}});
  client.write('position',{x:8.5,y:65,z:8.5,dx:0,dy:0,dz:0,yaw:0,pitch:0,flags:{},teleportId:1});
  const chunk = new Chunk();
  for(let x=0;x<16;x++)for(let z=0;z<16;z++)chunk.setBlockStateId(new Vec3(x,64,z),data.blocksByName.stone.defaultState);
  for(let y=65;y<=67;y++)for(const x of [6,10])chunk.setBlockStateId(new Vec3(x,y,8),data.blocksByName.oak_log.defaultState);
  const template = {heightmaps:[],chunkData:chunk.dump(),blockEntities:[],...chunk.dumpLight()};
  for(let x=-2;x<=2;x++)for(let z=-2;z<=2;z++)client.write('map_chunk',{x,z,...template});
  const items = Array.from({length:46},()=>({itemCount:0}));
  if (ready) items[36]={itemId:data.itemsByName.stone_pickaxe.id,itemCount:1,
    addedComponentCount:0,removedComponentCount:0,components:[],removeComponents:[]};
  client.on('block_dig',packet=>{
    if(packet.status===0) {
      const p=packet.location;
      assert.equal(session.bot.blockAt(new Vec3(p.x,p.y,p.z)).name,'oak_log');
      console.log('block_dig → oak_log', p);
      result.resolve('dig');
    }
  });
  client.write('window_items',{windowId:0,stateId:1,items,carriedItem:{itemCount:0}});
  client.write('update_health',{health:20,food:20,foodSaturation:5});
});
async function run(){
  await once(server,'listening');
  const {port,address}=server.socketServer.address();
  assert.equal(address,host);
  const mission={mode:'stone',finish:result.resolve};
  const fake={async systemOne({questions}){
    calls++;
    const answers={};
    for(const [k,q] of Object.entries(questions)) {
       const keys=Object.keys(q.criteria);
       const choice=keys.includes('work')?'work':keys[0];
       answers[k]={type:'choice',choice,confidence:1,probabilities:Object.fromEntries(keys.map(i=>[i,+(i===choice)]))};
    }
    return {answers};
  }};
  const client = real ? new Starlord({port:Number(process.argv[3] || 8000),onDecision:r=>{
    calls++;
    console.log(r.model,r.kind,JSON.stringify(r.answers));
  }}) : fake;
  session=createSession({host,port,username,auth:'offline',version},client,{stateDirectory,mission});
  session.bot.on('error',result.reject);
  const reason=await Promise.race([result.promise,session.closed.then(e=>{throw Error('early close: '+JSON.stringify(e))})]);
  const {bot}=session;
  assert.equal(reason,ready?'goal':'dig');
  assert.equal(bot.version,version);
  assert.equal(bot.registry.version.version,775);
  assert.equal(bot.game.gameMode,'survival');
  assert.ok(bot._damageTypeNames.includes('in_fire'));
  assert.equal(bot.blockAt(new Vec3(8,64,8)).name,'stone');
  assert.equal(bot.inventory.count(data.itemsByName.stone_pickaxe.id),ready?1:0);
  assert.ok(ready ? calls===0 : calls>0);
  console.log('PASS', {reason,host,port,protocol:bot.registry.version.version,calls});
}
run().catch(e=>{ console.error(e);process.exitCode=1; }).finally(async()=>{
  if(session){ session.shutdown(); await session.closed; }
  const done=once(server,'close'); server.close(); await done; clearTimeout(timeout);
  process.exit(process.exitCode||0);
});
