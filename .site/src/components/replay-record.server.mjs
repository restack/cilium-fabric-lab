export const commit = 'e9e074f67179abf515a433c04feef858db473010';

export const sources = {
  gateway: '.site/src/content/docs/labs/gateway.md',
  linkLoss: '.site/src/content/docs/labs/link-loss.md',
  outage: '.site/src/content/docs/labs/cluster-outage.md',
  ipPlan: 'docs/02-ip-plan.md',
  verification: 'docs/05-verification.md',
  checks: 'tests/checks.sh',
  probe: 'tests/probe.py',
  verify: 'tests/verify.sh',
};

const G = (quote) => ['gateway', quote];
const V = (quote) => ['verification', quote];
const fact = (term, detail, ...cite) => ({ term, detail, cite });

export const diagram = [['ipPlan', '`203.0.113.10` (`client`)'], ['gateway', 'belongs to rack 1 and reaches `c1-w1`'],
  ['gateway', 'belongs to rack 2 and reaches `c1-w2`']];

const route = [
  'Routing entry for 198.19.1.10/32',
  '  Known via "bgp", distance 20, metric 0, vrf public, best',
  '  * 10.255.0.11, via br50001 onlink, weight 1',
  '  * 10.255.0.12, via br50001 onlink, weight 1',
  '  * 10.255.0.21, via br50001 onlink, weight 1',
  '  * 10.255.0.22, via br50001 onlink, weight 1',
];
const vip = G('Routing entry for 198.19.1.10/32');
const date = V('On 2026-12-13, `just verify` ran twice');
const firstRun = V('`20261213T141517Z-OAGmBT` (first)');
const secondRun = V('`20261213T142055Z-iz1ruK` (second)');
const healthy = V('| Both clusters healthy | 18 | 12 | 13 | 17 |');
const unready = V('| Local backends unready | 0 | 30 | 0 | 30 |');
const rate = [V('every 200 ms'), V('500 ms timeout')];
const cable = V('| Second | Cable, Gateway | 0/25 | 28/200 (14.0%) | 0/35 | 21.909 s |');
const cableHold = V('for 40 s with a 9 s BGP hold timer');
const ports = V('| Second | ToR, Gateway | 0/15 | 1/150 (0.7%) | 0/85 | 0.114 s |');
const portsHold = ['linkLoss', 'The all-port test lasted 30 seconds.'];
const runs = V('| Run ID | `20261213T135626Z-u1fgjx3d` | `20261213T140057Z-dhud76to` |');
const detected = V('| First mesh disconnect observed | 84.97 s | 106.45 s |');
const removed = V('| Cache revoked and remote service count dropped to zero | Never observed | 136.84 s |');
const lastFailed = V('| Last failed request started after pause | 179.99 s | 134.36 s |');
const pauseFailed = V('| Failed requests during the 180 s pause | 471/900 (52.3%) | 315/900 (35.0%) |');
const ttl30 = V('A 30 s TTL took about 137 s');

function httpWindow(failed, total, row) {
  const succeeded = total - failed;
  return { failed, total, row, succeeded, percent: (100 * succeeded / total).toFixed(1) };
}

function replies(term, c1, c2, row) {
  return { ...fact(term, `${c1} from c1, ${c2} from c2`, row), c1, c2 };
}

export const records = {
  request: {
    text: 'Envoy in c1 uses the global podinfo Service. A c1 backend answered this request. The exact switch, proxy and Pod are unknown.',
    facts: [
      fact('Gateway IP', '`198.19.1.10/32` in VRF public', vip, G('vrf public, best')),
      fact('Next hops on border1', 'Four VTEPs across two racks', G(route.slice(2).join('\n')),
        G('belongs to rack 1 and reaches `c1-w1`'), G('belongs to rack 2 and reaches `c1-w2`')),
      fact('Also possible', 'A reply from `c2`', G('A `c2` response is also valid')),
    ],
    recorded: 'From the Gateway lesson at `e9e074f`',
    evidence: [
      fact('Command', '`just lab curl 198.19.1.10 podinfo.fabric.lab | jq -r .message`',
        G('just lab curl 198.19.1.10 podinfo.fabric.lab | jq -r .message')),
      fact('Response', 'One observed response, kept without a run ID or timestamp', G('One observed response was `served by cluster c1`.')),
      fact('Record', 'An excerpt from the running default lab, in the Gateway lesson', G('an excerpt from the running default lab')),
    ],
    excerpt: { term: 'Route on border1', src: 'gateway', lines: route },
    links: [['Trace a Gateway request', '/labs/gateway/'], ['Racks and VTEPs', '/reference/ip-plan/#racks-and-tors']],
    source: ['gateway', ''],
    cite: [vip],
  },
  remove: {
    text: 'A temporary Pod in c1 called the global Service directly. When the local replicas became unready, only c2 could answer. The verifier restored readiness after the test.',
    facts: [
      replies('Both clusters healthy', 13, 17, healthy),
      replies('c1 replicas unready', 0, 30, unready),
    ],
    recorded: 'Run `20261213T142055Z-iz1ruK`, 2026-12-13',
    evidence: [
      fact('Method', 'Readiness only. Each c1 replica got `POST /readyz/disable`, then `/readyz/enable` after the check. No pod was deleted',
        ['verify', 'marks podinfo pods unready via /readyz/disable'], ['checks', '"http://localhost:9898/readyz/${action}"'],
        ['verify', 'set_podinfo_ready enable']),
      fact('Sampling', '30 requests per condition, one after another, each with a 2 s timeout',
        V('sent 30 requests per scenario'), ['probe', 'for _ in range(count):'], ['probe', '3 if service == "edge" else 2']),
      fact('Caller', 'A temporary pod in the `demo` namespace of c1, calling `podinfo.demo.svc:9898`',
        ['checks', 'run "mesh-probe-$RANDOM" --rm'], ['probe', 'PODINFO = "http://podinfo.demo.svc:9898/"']),
      fact('Pass rule', 'HTTP 200 and an expected cluster in every response body', V('returned HTTP 200 and an expected cluster in the body')),
      fact('Record', 'Second full run `20261213T142055Z-iz1ruK` on 2026-12-13', secondRun, date),
      fact('Earlier run', '`20261213T141517Z-OAGmBT` split 18 to c1 and 12 to c2, then 0 and 30 with c1 unready',
        firstRun, healthy, unready),
    ],
    links: [['ClusterMesh and hub availability', '/reference/verification/#clustermesh-and-hub-availability'],
      ['Inspect ClusterMesh sharing', '/labs/mesh/']],
    source: ['verification', '#clustermesh-and-hub-availability'],
    cite: [['probe', 'PODINFO = "http://podinfo.demo.svc:9898/"'], unready],
  },
  tor: {
    trials: {
      cable: {
        http: httpWindow(28, 200, cable),
        text: 'leaf2a lost its cable to c1-w2 for 40 s. Its shared bridge stayed up, so route withdrawal could wait for BGP timers. A 9 s hold timer and 15 s graceful restart allow up to 24 s.',
        facts: [
          fact('Before the cut', '0 of 25 failed', cable),
          fact('During the cut', '28 of 200 timed out, 14.0%', cable),
          fact('After restore', '0 of 35 failed', cable),
          fact('Last timeout started', '21.909 s after the cut', cable),
        ],
      },
      ports: {
        http: httpWindow(1, 150, ports),
        text: 'Every spine and server port on leaf1a went down for 30 s. The rack nodes lost carrier on those links, and Linux can drop that next hop at once.',
        facts: [
          fact('Before the fault', '0 of 15 failed', ports),
          fact('During the fault', '1 of 150 timed out, 0.7%', ports),
          fact('After restore', '0 of 85 failed', ports),
          fact('Last timeout started', '0.114 s after the cut', ports),
        ],
      },
    },
    recorded: 'Run `20261213T142055Z-iz1ruK`, 2026-12-13',
    evidence: [
      fact('Sampling', 'A new request every 200 ms with a 500 ms timeout. Every failure was a timeout.', ...rate,
        V('All failures were timeouts.')),
      fact('Path', '`client` to `198.19.1.10` for both faults', V('runs from `client` to `198.19.1.10`')),
      fact('Fault length', 'One cable for 40 s, all data ports for 30 s', cableHold, portsHold),
      fact('API path', '`ops` to `10.80.1.11:6443/version` during the all-port fault. 0 of 15 failed before, 0 of 150 during and 0 of 85 after restore',
        V('runs from `ops` to `10.80.1.11:6443/version`'), V('| Second | ToR, API | 0/15 | 0/150 | 0/85 | — |')),
      fact('Record', 'Second full run `20261213T142055Z-iz1ruK` on 2026-12-13', secondRun, date),
      fact('Earlier run', '`20261213T141517Z-OAGmBT` had 23 of 200 cable timeouts, the last at 21.112 s. Restoring all leaf1a ports together produced 4 of 35 Gateway timeouts',
        firstRun, V('| First | Cable, Gateway | 0/25 | 23/200 (11.5%) | 0/35 | 21.112 s |'),
        V('| First | ToR, Gateway | 0/15 | 0/150 | 4/35 | — |'), ['linkLoss', 'Restoring all ports together produced four Gateway']),
    ],
    links: [['Cable and ToR port loss', '/reference/verification/#cable-and-tor-port-loss'],
      ['One cable or an entire switch?', '/labs/link-loss/']],
    source: ['verification', '#cable-and-tor-port-loss'],
    cite: [vip, cableHold, V('15 s graceful restart'), V('the combined 24 s window'), portsHold, cable, ports,
      ['linkLoss', 'Linux can exclude that next hop immediately.'], V('so route withdrawal can depend on BGP timers')],
  },
  freeze: {
    text: 'Docker paused all three c2 nodes for 180 s. A Pod on c1-cp kept calling the global Service. The 30 s cache TTL started when Cilium detected the disconnect.',
    http: httpWindow(315, 900, pauseFailed),
    facts: [
      fact('Timeouts during pause', '315 of 900, 35.0%', pauseFailed),
      fact('After removal until resume', 'All 216 reached c1', V('All 216 requests after observed removal and before resume reached `c1`.')),
      fact('First c2 reply after resume', 'Request started 43.34 s after resume', V('| First request served by `c2` after resume, by start time | 6.97 s | 43.34 s |')),
    ],
    events: [
      fact('Disconnect first seen', '106.45 s', detected),
      fact('Last failed request started', '134.36 s', lastFailed),
      fact('Removal first seen', '136.84 s', removed),
    ],
    elapsed: fact('Time from detection to removal', '30.39 s', V('30.39 s after the observed disconnect')),
    recorded: 'Run `20261213T140057Z-dhud76to`, 2026-12-13',
    evidence: [
      fact('Sampling', 'A new request every 200 ms with a 500 ms timeout. Mesh metrics about every two seconds.', ...rate,
        V('about every two seconds')),
      fact('Clock', 'Event times are first observations, counted from the first pause command',
        V('first observations relative to the first pause command')),
      fact('Baseline', '26 of 26 succeeded and both clusters answered', V('All 26 baseline requests succeeded'),
        V('Both clusters must answer during a healthy baseline')),
      fact('After resume', '0 of 224 failed', V('| Failed requests after resume | 22/224 | 0/224 |')),
      fact('Record', 'Run `20261213T140057Z-dhud76to` on 2026-12-13 with a 30 s cache TTL', runs,
        V('Cache TTL comparison on 2026-12-13'), ttl30),
      fact('Default TTL of 0 s', 'Run `20261213T135626Z-u1fgjx3d`. Disconnect first seen at 84.97 s. Removal never observed. 471 of 900 timed out during the pause',
        runs, ['outage', 'Default TTL of 0 s'], detected, removed, pauseFailed),
      fact('Scope', 'One run per setting. Detection times differed between the two runs',
        V('Each setting was measured once'), V('Detection times differed between runs')),
      fact('Not tested', 'A power cut or a network partition could change detection times',
        V('a network partition could have different detection times')),
    ],
    links: [['Cache TTL comparison', '/reference/verification/#cache-ttl-comparison-on-2026-12-13'],
      ['Freeze a workload cluster', '/labs/cluster-outage/']],
    source: ['verification', '#cache-ttl-comparison-on-2026-12-13'],
    cite: [V('pauses `c2-cp`, `c2-w1` and `c2-w2` with Docker'), pauseFailed, ttl30, removed, V('Every failed request was a timeout.'),
      ['outage', 'Cilium starts the remote cache timer when it detects the disconnect.'],
      V('No traffic goes through an edge Gateway in this test.'), V('a pod on `c1-cp`'), V('`podinfo.demo.svc:9898`')],
  },
};

export function replayRecord(id, trial) {
  return trial ? records[id].trials[trial] : records[id];
}
