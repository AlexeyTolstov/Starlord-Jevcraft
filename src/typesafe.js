'use strict';
// Preserve Jevcraft's public System One interface. Only the loopback endpoint is contacted.
const { leanRequest } = require('./decisions/lean');
const MODEL = process.env.JEV_MODEL || 'xsdfasfgsa/Starlord-0.8B-v2.1-preview';

class TypeSafeError extends Error {
  constructor(message, { status, requestId, body } = {}) {
    super(message);
    this.name = 'TypeSafeError';
    this.status = status;
    this.requestId = requestId;
    this.body = body;
  }
}

// Question builders. `criteria` labels are what the model chooses between, so
// every label carries a description saying what belongs in it and what doesn't.
const choice = (instructions, criteria) => ({ type: 'choice', instructions, criteria });
const noul = (instructions, criteria = null) => ({ type: 'noul', instructions, criteria });
const score = (instructions, criteria) => ({ type: 'score', instructions, criteria });

// Bind every nested classifier call to the same player-request lifetime,
// including catalog traversal and command argument classification.
function withRequestSignal(client, signal) {
  return { systemOne(args) {
    signal.throwIfAborted();
    return client.systemOne({ ...args, signal: args.signal ? AbortSignal.any([signal, args.signal]) : signal });
  } };
}

// A stage of a call, marked on its trace as milliseconds since the trace
// began (trace.t0) and kept in order: { stage, ms, ...extra }. Cheap and
// always on; a trace with no t0 is left alone.
function stage(trace, name, extra = null) {
  if (!trace || !Number.isFinite(trace.t0)) return;
  (trace.stages ||= []).push({ stage: name, ms: Math.round(performance.now() - trace.t0), ...(extra || {}) });
}

// A choice's answer is the option with the highest probability (the
// service's Choice contract), read from the distribution it returns: now
// and then the `choice` field names one a hundredth below another in the
// same response (36 of 12,070 judgments in the flight records of
// 2026-09-27 and 28, each by 0.01). mid-242-bc-fortress-2 took
// break_spawner at 0.26 over leave_and_heal at 0.27 and died of it
// (note 623); what is taken, logged and weighed must be the one the
// distribution puts first. A tie keeps the service's pick; `served` keeps
// what it said.
function pickByDistribution(response) {
  for (const answer of Object.values(response?.answers || {})) {
    const p = answer?.probabilities;
    if (!answer || typeof answer.choice !== 'string' || !p || typeof p !== 'object') continue;
    const mine = Number(p[answer.choice]) || 0;
    let best = answer.choice, top = mine;
    for (const [key, value] of Object.entries(p)) if (Number(value) > top) { best = key; top = Number(value); }
    if (best !== answer.choice) { answer.served = { choice: answer.choice, probability: mine }; answer.choice = best; }
  }
  return response;
}

const unit = x => Number.isFinite(x) && x >= 0 && x <= 1;
function checked(response, questions) {
  function invalid(key) {
    throw Object.assign(new Error('Invalid ' + MODEL + ' response: ' + key), { name: 'BadAnswer' });
  }
  if (!response?.answers || Object.keys(response.answers).length !== Object.keys(questions).length) invalid('questions');
  for (const [id, q] of Object.entries(questions)) {
    const a = response.answers[id];
    if (!a || a.type !== q.type) invalid(id);
    if (q.type === 'noul') {
      if (!unit(a.noul)) invalid(id);
      continue;
    }
    const keys = Object.keys(q.criteria);
    const p = a.probabilities;
    if (!unit(a.confidence) || !p || keys.length !== Object.keys(p).length ||
        !keys.every(key => Object.hasOwn(p, key) && unit(p[key])) ||
        Math.abs(Object.values(p).reduce((x,y) => x + y, 0) - 1) > 1e-4) invalid(id);
    if (q.type === 'choice') {
      if (typeof a.choice !== 'string' || !Object.hasOwn(q.criteria, a.choice)) invalid(id);
    } else if (q.type !== 'score' || !Number.isFinite(a.score) || a.score < 0 || a.score > keys.length - 1) invalid(id);
  }
  return pickByDistribution(response);
}

class Starlord {
  constructor({port = 8000, timeout = 180000, onDecision, onLimit, limit = Infinity} = {}) {
    if (!Number.isInteger(port) || port < 1 || port > 65535) throw new RangeError('Invalid port');
    this.endpoint = 'http://127.0.0.1:' + port + '/v1/systemone';
    Object.assign(this, {timeout, onDecision, onLimit, limit, calls: 0, pending: 0, model: MODEL});
  }

  async systemOne({state, questions, run, kind, trace, signal}) {
    signal?.throwIfAborted();
    if (this.calls + this.pending >= this.limit) {
      if (!this.pending) this.onLimit?.();
      throw Object.assign(new Error('Decision budget reached'), {name:'Cancelled'});
    }
    this.pending++;
    const start = performance.now();
    const timeout = AbortSignal.timeout(this.timeout);
    let response;
    try {
      const payload = leanRequest({state, questions});
      const body = JSON.stringify({...payload, model:MODEL});
      stage(trace, 'sent', {chars:body.length});
      const result = await fetch(this.endpoint, {
        method:'POST', headers:{'Content-Type':'application/json'}, redirect:'error', body,
        signal:signal ? AbortSignal.any([signal, timeout]) : timeout,
      });
      stage(trace, 'headers', {status:result.status});
      const text = await result.text();
      if (!result.ok) throw new TypeSafeError(MODEL + ' ' + result.status + ': ' + text.slice(0,500), {status:result.status});
      signal?.throwIfAborted();
      response = checked(JSON.parse(text), questions);
      stage(trace, 'parsed');
      this.calls++;
      this.onDecision?.({call:this.calls, kind, ...payload, ...response, latencyMs:Math.round(performance.now()-start)});
      return response;
    } finally {
      this.pending--;
      try {
        if (!signal?.aborted) this.ledger?.record({run, kind, usage:response?.usage, latencyMs:performance.now()-start, ok:!!response});
      } catch (e) { console.error('[ledger]',e.message); }
    }
  }
}

module.exports = { Starlord, TypeSafe:Starlord, TypeSafeError, choice, noul, score, withRequestSignal, stage, pickByDistribution, checked };
