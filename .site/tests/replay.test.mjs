import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { root } from '../scripts/site.mjs';
import { initial, labels, links, nodes, pick, replays, select, view } from '../src/components/replay.mjs';
import { diagram, records, replayRecord, sources } from '../src/components/replay-record.server.mjs';

const flat = (text) => text.replace(/\s+/g, ' ');
const texts = Object.fromEntries(Object.entries(sources).map(([key, file]) => [key, readFileSync(root + file, 'utf8')]));
const standaloneNumberOrIP = /(?<![\w.])\d+(?:\.\d+)*(?!\w)/g;
const numbers = (text) => text.match(standaloneNumberOrIP) ?? [];
const shows = (replay) => replay.trials ?? [replay];
const record = (replay, shown) => replayRecord(replay.id, replay.trials && shown.id);
const factsFor = (rec) => rec.events ? [...rec.facts, ...rec.events, rec.elapsed] : rec.facts;

test('every quote still appears in its source', () => {
  const cites = [...diagram];
  for (const replay of replays) {
    const rec = records[replay.id];
    for (const shown of shows(replay)) cites.push(...factsFor(record(replay, shown)).flatMap((f) => f.cite));
    cites.push(...rec.evidence.flatMap((f) => f.cite), ...rec.cite);
    if (rec.excerpt) assert.ok(texts[rec.excerpt.src].includes(rec.excerpt.lines.join('\n')), replay.id + ' excerpt');
  }
  for (const [src, quote] of cites) assert.ok(flat(texts[src]).includes(flat(quote)), `${sources[src]} lacks "${quote}"`);
});

function assertCellOrder({ cite, detail }) {
  const cells = numbers(cite[0][1]);
  let at = 0;
  for (const n of numbers(detail)) {
    at = cells.indexOf(n, at);
    assert.ok(at >= 0, `"${detail}" does not follow "${cite[0][1]}"`);
    at++;
  }
}

test('every figure on the page comes from a quoted source', () => {
  const fixed = new Set(diagram.flatMap(([, quote]) => numbers(quote)));
  for (const n of [labels.client, ...labels.tors.map((t) => String(t.rack))]) assert.ok(fixed.has(n), n);
  for (const replay of replays) {
    const rec = records[replay.id];
    const facts = shows(replay).flatMap((shown) => factsFor(record(replay, shown)));
    const cited = new Set([...facts, ...rec.evidence].flatMap((f) => f.cite).concat(rec.cite).flatMap(([, q]) => numbers(q)));
    const words = [replay.action, replay.hint, replay.path, rec.recorded, ...rec.evidence.flatMap((f) => [f.term, f.detail])];
    for (const shown of shows(replay)) {
      const { text, caption } = record(replay, shown);
      words.push(shown.name, shown.path, shown.headline, text, caption, ...Object.values(shown.notes));
    }
    for (const word of words.filter(Boolean)) {
      for (const n of numbers(word)) assert.ok(cited.has(n), `${replay.id}: ${n} in "${word}" has no source`);
    }
    for (const fact of [...facts, ...rec.evidence]) if (fact.cite.length === 1) assertCellOrder(fact);
  }
});

test('the diagram ToRs are the next hops on border1', () => {
  const hops = records.request.excerpt.lines.filter((l) => l.trim().startsWith('*')).map((l) => l.match(/[\d.]+/)[0]);
  assert.deepEqual(labels.tors.map((t) => t.vtep), hops);
});

test('the page opens with no replay and no evidence', () => {
  const shown = view(initial);
  assert.deepEqual([shown.marks, shown.notes, shown.status], [{}, {}, '']);
  assert.match(shown.path, /c0 stays outside the mesh/);
});

test('the first Send Request shows the recorded Gateway response', () => {
  const shown = view(select('request'));
  assert.equal(shown.status, 'Send Request replay. The response read “served by cluster c1”.');
  assert.deepEqual([shown.marks.vip, shown.marks.c1, shown.marks.c2, shown.marks.caller], ['observed', 'observed', 'possible', 'off']);
  for (const id of ['leaf1a', 'leaf1b', 'leaf2a', 'leaf2b', 'w1', 'w2']) assert.equal(shown.marks[id], 'possible');
});

test('replays that skip the Gateway dim the whole fabric path', () => {
  for (const id of ['remove', 'freeze']) {
    const { marks } = view(select(id));
    for (const hop of ['client', 'vip', 'leaf1a', 'leaf2b', 'w1', 'vip-leaf2a', 'w2-svc']) assert.equal(marks[hop], 'off');
    assert.equal(marks.caller, 'observed');
  }
  const remove = view(select('remove'));
  assert.deepEqual([remove.marks.c1, remove.marks.c2, remove.notes.c1], ['down', 'observed', 'unready']);
  const freeze = view(select('freeze'));
  assert.deepEqual([freeze.marks.c1, freeze.marks.c2, freeze.notes.caller], ['observed', 'down', 'c1-cp']);
});

test('the two readiness samples keep the response split of the second run', () => {
  for (const { c1, c2, cite } of records.remove.facts) {
    assert.equal(c1 + c2, 30);
    assert.deepEqual(numbers(cite[0][1]).slice(-2).map(Number), [c1, c2]);
  }
});

test('Disconnect ToR starts with the cable and switches to the whole ToR', () => {
  const cable = select('tor');
  assert.equal(cable.trial, 'cable');
  let shown = view(cable);
  assert.deepEqual([shown.marks['leaf2a-w2'], shown.marks.leaf1a], ['down', 'possible']);
  assert.match(shown.status, /one cable\. 28 of 200/);
  shown = view(pick(cable, 'ports'));
  assert.deepEqual([shown.marks.leaf1a, shown.marks['vip-leaf1a'], shown.marks['leaf2a-w2']], ['down', 'down', 'possible']);
  assert.match(shown.status, /all data ports\. 1 of 150/);
  assert.equal(view(select('tor')).marks.leaf1a, 'possible', 'choosing the replay again starts at the cable');
  assert.throws(() => pick(select('request'), 'ports'), /Unknown trial/);
});

test('HTTP success uses the fault window for each experiment', () => {
  for (const [sample, label, rate] of [
    [records.tor.trials.cable.http, 'Cable, Gateway', '86.0'],
    [records.tor.trials.ports.http, 'ToR, Gateway', '99.3'],
    [records.freeze.http, 'Failed requests during the 180 s pause', '65.0'],
  ]) {
    const { row: [source, row], failed, total, succeeded, percent } = sample;
    assert.ok(texts[source].includes(row) && row.includes(label) && row.includes(`${failed}/${total}`), row);
    assert.equal(succeeded + failed, total);
    assert.equal(percent, rate);
  }
});

test('Freeze Cluster keeps detection, removal and the last failure apart', () => {
  const seconds = (term) => parseFloat(records.freeze.events.find((f) => f.term === term).detail);
  const detected = seconds('Disconnect first seen');
  const removed = seconds('Removal first seen');
  const lastFailed = seconds('Last failed request started');
  assert.ok(view(select('freeze')).status.includes(`${removed} s, c1 first reported zero remote Services`));
  assert.ok(records.freeze.facts.some((fact) => fact.detail === 'Request started 43.34 s after resume'));
  assert.equal((removed - detected).toFixed(2) + ' s', records.freeze.elapsed.detail);
  assert.ok(detected < lastFailed && lastFailed < removed);
});

test('replays mark only diagram parts that exist and have a record', () => {
  const parts = new Set([...nodes, ...links]);
  for (const replay of replays) {
    assert.ok(records[replay.id], replay.id);
    for (const shown of shows(replay)) {
      assert.ok(record(replay, shown).facts.length, `${replay.id}/${shown.id} has no figures`);
      for (const id of [...Object.keys(shown.marks), ...Object.keys(shown.notes)]) assert.ok(parts.has(id), id);
      assert.equal(shown.marks.svc, 'observed', `${replay.id} goes through the global Service`);
    }
  }
  assert.deepEqual(Object.keys(records), replays.map((r) => r.id));
  assert.throws(() => select('missing'), /Unknown replay/);
});
