import test from 'node:test';
import { inventory } from '../scripts/inventory.mjs';
import assert from 'node:assert/strict';
import { docLink, reference, repo, route, withBase } from '../scripts/site.mjs';

test('site URLs work at the domain root and at a project path', () => {
  for (const prefix of ['', '/cilium-fabric-lab']) {
    const path = '/labs/mesh/#discovery';
    assert.equal(withBase(path, prefix), prefix + path);
    assert.equal(withBase(prefix + path, prefix), prefix + path);
    for (const other of ['#fragment', 'https://github.com/', '//example.org/path']) {
      assert.equal(withBase(other, prefix), other);
    }
  }
});

test('resolve document links to a local guide, diagram or repository source', () => {
  assert.equal(route('README.md'), '/reference/');
  assert.equal(docLink('https://cilium.restack.tech/start/'), '/start/');
  assert.equal(docLink('https://rdma.restack.tech/'), 'https://rdma.restack.tech/');
  assert.equal(docLink('04-runbook.md#access'), '/reference/runbook/#access');
  assert.equal(docLink('architecture.html#ns'), '/architecture.html#ns');
  assert.equal(docLink('images/topology.svg'), '/figures/topology.svg');
  assert.equal(docLink('../lab/plan.yaml'), repo + '/blob/main/lab/plan.yaml');
  assert.equal(docLink('../lab/'), repo + '/tree/main/lab/');
  assert.throws(() => docLink('../../private.txt'), /Unknown source/);
  assert.throws(() => docLink('99-missing.md'), /Unknown source/);
});

test('preserve examples in fenced blocks while rewriting prose', () => {
  const source = '# Verify\n[page](01-architecture.md)\n```md\n[example](missing.md)\n```';
  const output = reference('05-verification.md', source, 1);
  assert.ok(output.includes('title: "Verify"'));
  assert.ok(output.includes('[page](/reference/architecture/)'));
  assert.ok(output.includes('[example](missing.md)'));
});

test('the port explorer locates the cable in the lab and isolates the management node', () => {
  const { nodes } = inventory();
  const edge = nodes.find(n => n.name === 'c1-w2');
  assert.equal(edge.sessions.find(s => s.nic === 'pub0').port, 'leaf2a:eth11');
  const hub = nodes.find(n => n.name === 'c0-cp');
  assert.deepEqual(hub.sessions.map(s => s.vrf), ['private', 'private']);
  for (const node of nodes) {
    assert.equal(new Set(node.sessions.map(s => s.nic)).size, node.sessions.length);
  }
});
