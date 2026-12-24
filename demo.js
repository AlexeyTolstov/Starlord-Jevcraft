'use strict';
const fs = require('node:fs');
const { Starlord } = require('./src/typesafe');
const { decide, ask, all } = require('./src/decisions');

function cases() {
  return fs.readFileSync(require.resolve('./tests/cases.jsonl'), 'utf8').trim().split('\n').map(line => JSON.parse(line));
}
async function replay(client, c) {
  const d = await decide(c.question, { client, bot:null, goal:{}, tree:structuredClone(c.tree), state:c.state });
  if (d.safetyRule || d.standIn || d.stale || !d.judgments?.length) throw new Error('No model decision: ' + c.name);
  return d.noneGood ? 'none_good' : d.path[0];
}
async function demo(port) {
  const client = new Starlord({port, onDecision:r => console.log(client.model, r.kind, JSON.stringify(r.answers))});
  // A smoke test must terminate even when the game would hold and retry.
  const send = client.systemOne.bind(client);
  client.systemOne = args => send(args).catch(e => { throw Object.assign(e, {name:'BadAnswer'}); });
  const c = cases().find(x => x.name === 'shield-skeleton-at-5-health');
  console.log('Jevcraft:', all().length, 'вопроса. Запись игры: у бота 5 HP, скелет натягивает лук.');
  const action = await replay(client, c);
  console.log('shot_answer →', action, '| Ожидание автора записи:', c.expect.join(', '));
  await ask(client, {state:{request:'Starlord, get a stone pickaxe now!', request_body:'get a stone pickaxe now!',
    bot_names:['Starlord'], explicitly_addressed:true}, questions:{
    addressed:['intake_addressed'], urgency:['intake_urgency'],
  }});
  console.log('OK: Jevcraft → ' + client.model + ' → Jevcraft. Проверены choice, noul и score. Мир не запускался.');
}
if (require.main === module) demo(Number(process.argv[2] || 8000)).catch(e => { console.error(e); process.exitCode = 1; });
module.exports = {demo, replay, cases};
