import { readFileSync } from 'node:fs';
import { parse } from 'yaml';
import { root } from './site.mjs';

const read = (path) => parse(readFileSync(root + path, 'utf8'));

// Publish the port map only. Node configs and the lab plan never enter the artifact.
export function inventory() {
  const { clusters, fabric } = read('lab/plan.yaml');
  const { links } = read('lab/fabric.clab.yml').topology;
  const nodes = clusters.flatMap((cluster) => {
    const source = 'bootstrap/releases/cilium-fabric/values/clusters/' + cluster.name + '.yaml';
    const { resources } = read(source);
    return cluster.nodes.map(({ name, edge, rack }) => {
      const selector = rack + (edge ? '-edge' : '');
      const config = resources.find((r) => r.kind === 'CiliumBGPClusterConfig' && r.metadata.name === selector);
      const [instance] = config.spec.bgpInstances;
      const ports = links.filter(({ endpoints }) => endpoints.some((ep) => ep.startsWith(name + ':')));
      const sessions = instance.peers.map(({ name: peer, peerAddress, peerASN, peerConfigRef }) => {
        const vrf = peerConfigRef.name;
        const router = peer.slice(0, -vrf.length - 1);
        const nic = name + ':' + (vrf === 'public' ? 'pub' : 'prv');
        const link = ports.find(({ endpoints }) => endpoints.some((ep) => ep.startsWith(nic))
          && endpoints.some((ep) => ep.startsWith(router + ':')));
        if (!link) throw Error('No matching link from ' + name + ' to ' + peer);
        return {
          nic: link.endpoints.find((ep) => ep.startsWith(nic)).split(':')[1],
          port: link.endpoints.find((ep) => ep.startsWith(router + ':')),
          vrf, address: peerAddress, asn: peerASN,
        };
      });
      return { name, rack, selector, source, asn: instance.localASN, sessions };
    });
  });
  return {
    nodes, clusters: clusters.length, workloads: clusters.filter((c) => c.name !== 'c0').length,
    spines: fabric.spines.length, leaves: fabric.racks.flatMap((r) => r.tors).length,
  };
}
