'use strict';

const path = require('node:path');
const fs = require('node:fs');
const { Starlord } = require('./src/typesafe');
const { createSession } = require('./src/session');
const { reconnect } = require('./src/reconnect');

const username = process.env.BOT_NAME || 'Starlord';
if (!/^[a-zA-Z0-9_]{1,16}$/.test(username)) throw new Error('Invalid Minecraft bot name');
const config = {host:'127.0.0.1', port:Number(process.env.MC_PORT || 25565), version:'26.1', username, auth:'offline'};
const world = process.argv[2] || 'default', mode = process.argv[3] || 'stone';
const limit = Number(process.argv[4] || 50);
if (!/^[a-zA-Z0-9_-]{1,48}$/.test(world) || !['stone','full'].includes(mode) || !Number.isSafeInteger(limit) || limit < 1)
  throw new Error('Usage: node index.js world-id stone|full positive-limit');
  
process.env.JEV_NO_QUIET_RESTART = '1';
delete process.env.OPENROUTER_API_KEY;
process.env.BUILD_DESIGNER = 'jev'; // upstream name for local templates
delete process.env.JEV_DRILL_PREFER;
delete process.env.MC_WORLD_ID;
const root = path.join(__dirname, 'runs');
const dir = path.join(root, new Date().toISOString().replaceAll(':','-') + '-' + process.pid);
const stateDirectory = path.join(root, 'bot-data', world);
fs.mkdirSync(dir,{recursive:true});
fs.mkdirSync(stateDirectory,{recursive:true});
process.env.JEV_MISSING_OPTIONS = path.join(dir,'missing-options.jsonl');
const record = row => fs.appendFileSync(path.join(dir,'decisions.jsonl'),JSON.stringify({at:new Date(),...row})+'\n');
const controller = new AbortController();
let stop, lastStep, session, failures = 0;
const inventory = bot => bot?.inventory?.items().map(({name,count})=>({name,count})) || [];
function finish(reason, error) {
  if (stop) return;
  const items = inventory(session?.bot);
  if (mode === 'stone' && items.some(i=>i.name === 'stone_pickaxe' && i.count > 0) && ['limit','blocked'].includes(reason)) reason='goal';
  stop = {stop:reason, error, mode, world, username, model:client.model, calls:client.calls, limit, items, lastStep, at:new Date()};
  controller.abort();
}
const client = new Starlord({limit, onLimit:()=>finish('limit'), onDecision:row=>{
  record({event:'decision',...row});
  console.log('[' + client.model + ']',row.call+'/'+limit,row.kind,Object.values(row.answers).map(a=>a.choice ?? a.score ?? a.noul).join(', '));
}});
const mission = {mode,finish,step(g,bot){
  const step = g.step || g.survivalAction;
  const key = JSON.stringify([step,g.lastError,g.decisions?.at(-1)?.at]);
  if (key === mission.previous) return;
  mission.previous = key;
  lastStep = step;
  record({event:'step',step,error:g.lastError,position:bot.entity.position,items:inventory(bot),health:bot.health});
}};
for (const signal of ['SIGINT','SIGTERM','SIGBREAK']) process.once(signal,()=>finish('interrupted'));
async function main(){
  console.log(username + ' • ' + client.model + ' • Minecraft 26.1 •',mode,'•',dir);
  try {
    await reconnect(()=> {
      session = createSession(config,client,{stateDirectory,mission});
      return session;
    },{signal:controller.signal,report:event=>{
      console.log('[connection]',event);
      failures = event.spawned ? 0 : failures+1;
      if (failures >= 3) finish('connection','Три попытки входа не удались. Проверь мир и режим авторизации.');
    }});
  } catch(e) { console.error(e); finish('error',e.message); }
  if (!stop) finish('error','Unexpected exit');
  fs.writeFileSync(path.join(dir,'summary.json'),JSON.stringify(stop,null,2));
  console.log('stop='+stop.stop,stop.error || '', '•',dir);
  return stop.stop==='goal'?0:stop.stop==='limit'?3:1;
}
main().then(code=>process.exit(code),e=>{console.error(e);process.exit(1);});
