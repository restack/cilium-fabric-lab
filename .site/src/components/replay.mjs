export const labels = {
  client: '203.0.113.10',
  tors: [
    { id: 'leaf1a', rack: 1, vtep: '10.255.0.11' },
    { id: 'leaf1b', rack: 1, vtep: '10.255.0.12' },
    { id: 'leaf2a', rack: 2, vtep: '10.255.0.21' },
    { id: 'leaf2b', rack: 2, vtep: '10.255.0.22' },
  ],
};

const tors = labels.tors.map((t) => t.id);
const proxy = (tor) => 'w' + labels.tors.find((t) => t.id === tor).rack;
const entry = ['client', 'vip', 'client-vip'];
const fabric = [
  ...tors, ...tors.map((t) => 'vip-' + t), ...tors.map((t) => t + '-' + proxy(t)), 'w1', 'w2', 'w1-svc', 'w2-svc',
];
const gateway = [...entry, ...fabric];
const direct = ['caller', 'caller-svc'];

export const nodes = ['client', 'vip', ...tors, 'w1', 'w2', 'caller', 'svc', 'c1', 'c2'];
export const links = ['client-vip', ...fabric.filter((id) => id.includes('-')), 'caller-svc', 'svc-c1', 'svc-c2'];

function mark(groups) {
  const priorities = ['off', 'possible', 'observed', 'down'];
  return Object.fromEntries(priorities.flatMap((state) => (groups[state] ?? []).map((id) => [id, state])));
}

export const replays = [
  {
    id: 'request',
    action: 'Send Request',
    hint: 'through the Gateway',
    path: 'client → 198.19.1.10/32 → one of four ToRs → Envoy on c1-w1 or c1-w2 → demo/podinfo → c1',
    headline: 'The response read “`served by cluster c1`”',
    marks: mark({ observed: [...entry, 'svc', 'svc-c1', 'c1'], possible: [...fabric, 'svc-c2', 'c2'], off: direct }),
    notes: { c1: 'replied', c2: 'possible' },
  },
  {
    id: 'remove',
    action: 'Remove Backend',
    hint: 'mark c1 pods unready',
    path: 'temporary pod in c1 → podinfo.demo.svc:9898 → c2. The Gateway is not on this path.',
    headline: 'c2 answered 30 of 30',
    marks: mark({ off: gateway, observed: [...direct, 'svc', 'svc-c2', 'c2'], down: ['svc-c1', 'c1'] }),
    notes: { c1: 'unready', c2: 'replied' },
  },
  {
    id: 'tor',
    action: 'Disconnect ToR',
    hint: 'one cable or a switch',
    trials: [
      {
        id: 'cable',
        name: 'One cable',
        path: 'client → 198.19.1.10/32 → ToRs → Envoy on c1 → demo/podinfo, with leaf2a:eth11 down',
        headline: '28 of 200 new requests timed out',
        marks: mark({
          observed: [...entry, 'svc'], possible: [...fabric, 'svc-c1', 'svc-c2', 'c1', 'c2'], off: direct, down: ['leaf2a-w2'],
        }),
        notes: { leaf2a: 'eth11 down' },
      },
      {
        id: 'ports',
        name: 'All data ports',
        path: 'client → 198.19.1.10/32 → ToRs → Envoy on c1 → demo/podinfo, with every leaf1a data port down',
        headline: '1 of 150 new requests timed out',
        marks: mark({
          observed: [...entry, 'svc'], possible: [...fabric, 'svc-c1', 'svc-c2', 'c1', 'c2'], off: direct,
          down: ['leaf1a', 'vip-leaf1a', 'leaf1a-w1'],
        }),
        notes: { leaf1a: 'ports down' },
      },
    ],
  },
  {
    id: 'freeze',
    action: 'Freeze Cluster',
    hint: 'pause every c2 node',
    path: 'caller on c1-cp → podinfo.demo.svc:9898 → c1 once c2 is removed. The Gateway is not on this path.',
    headline: 'At 136.84 s, c1 first reported zero remote Services',
    marks: mark({ off: gateway, observed: [...direct, 'svc', 'svc-c1', 'c1'], down: ['svc-c2', 'c2'] }),
    notes: { caller: 'c1-cp', c1: 'replied', c2: 'paused' },
  },
];

export const idle = {
  path: 'Two ways into the global podinfo Service. Clients use the c1 edge Gateway and pods in c1 call it directly. c0 stays outside the mesh.',
};

export const initial = Object.freeze({ replay: null, trial: null });

export function select(id) {
  const replay = replays.find((r) => r.id === id);
  if (!replay) throw Error('Unknown replay ' + id);
  return { replay: id, trial: replay.trials ? replay.trials[0].id : null };
}

export function pick(state, trial) {
  const replay = replays.find((r) => r.id === state.replay);
  if (!replay?.trials?.some((t) => t.id === trial)) throw Error('Unknown trial ' + trial);
  return { ...state, trial };
}

export const plain = (text) => text.replaceAll('`', '');

// What the page shows for a state: the diagram marks and notes, the path caption and the status to announce.
export function view(state) {
  const replay = replays.find((r) => r.id === state.replay);
  if (!replay) return { marks: {}, notes: {}, path: idle.path, status: '' };
  const shown = replay.trials?.find((t) => t.id === state.trial) ?? replay;
  const name = shown === replay ? '' : ', ' + shown.name.toLowerCase();
  return {
    marks: shown.marks,
    notes: shown.notes,
    path: shown.path ?? replay.path,
    status: replay.action + ' replay' + name + '. ' + plain(shown.headline) + '.',
  };
}
