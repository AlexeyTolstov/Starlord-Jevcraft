'use strict';

function nextGoal(mode, saved, bot) {
  if (!['stone', 'full'].includes(mode)) throw new Error('Unknown goal');
  const spec = mode === 'stone'
    ? { kind: 'obtain', item: 'stone_pickaxe', count: 1, deliver: false, request: 'Obtain a stone pickaxe for yourself' }
    : { kind: 'win', request: 'Beat the game' };
  if (saved?.mission === mode && saved.kind === spec.kind && ['running', 'recovering'].includes(saved.status)) return saved;
  return { ...spec, mission: mode, version: 1, from: bot.username, status: 'pending', createdAt: new Date().toISOString(),
    requesterPosition: null, initialInventory: bot.inventory.items().map(({ name, count }) => ({ name, count })) };
}
module.exports = { nextGoal };
