"""Route observed TRAIN decisions. A failure label requires both an opportunity and evidence."""
from collections import Counter
import math
from reward_kernel import check

NODES = ('P', 'S1', 'S2', 'D')
SCOPES = (*NODES, 'system')


def sampling_phase(schedule, successful_steps, width):
    """Resolve the producer's next sealed package layout from optimizer watermarks."""
    check(type(successful_steps) is int and successful_steps >= 0, 'invalid optimizer watermark')
    check(type(width) is int and width > 0, 'invalid package width')
    check(schedule.get('schema') == 'producer-sampling-curriculum-v1', 'invalid sampling curriculum')
    phases = schedule['phases']
    starts = [p['from_optimizer_step'] for p in phases]
    check(starts and starts[0] == 0 and all(type(n) is int and n >= 0 for n in starts)
          and starts == sorted(set(starts)), 'invalid sampling phase thresholds')
    check(len({p['id'] for p in phases}) == len(phases), 'duplicate sampling phase id')
    for p in phases:
        weights = p['sampling_weights']
        check(set(weights) in (set(NODES),set(SCOPES)) and all(type(n) is int and n >= 0 for n in weights.values())
              and sum(weights.values()) > 0, 'invalid per-node sampling weights')
        loss_weights = p['node_loss_weights']
        check(set(loss_weights) == {node for node, weight in weights.items() if weight} and
              all(type(weight) in (int, float) and math.isfinite(weight) and weight > 0
                  for weight in loss_weights.values()), 'invalid independent node loss weights')
    phase = next(p for p in reversed(phases) if successful_steps >= p['from_optimizer_step'])
    weights = phase['sampling_weights']
    total = sum(weights.values())
    counts = {node: divmod(width * weights[node], total) for node in SCOPES if weights.get(node)}
    quotas = {node: count for node, (count, _) in counts.items()}
    remainder = width - sum(quotas.values())
    for node in sorted(counts, key=lambda node: (-counts[node][1], SCOPES.index(node)))[:remainder]:
        quotas[node] += 1
    check(all(quotas.values()), 'package width cannot cover all active sampling nodes')
    return phase['id'], quotas

def fold_gate(gold, selected, allowed):
    gold,selected,allowed=map(set,(gold,selected,allowed))
    check(gold<=allowed and selected<=allowed,'fold refers to a foreign type')
    return gold==selected

def disposition(phase, cfg, node, *, observed, label_known, reachable, outcome, parent_exact=None):
    # These facts must come from a pinned parser/annotation/parent join; an absent
    # or timed-out request has no observed action. Peers are not prerequisites.
    stages={p['id']:p for p in cfg['phases']}
    check(phase in stages and node in ('P','S1','S2','D'),'unregistered scope')
    if node not in stages[phase]['nodes']:return 'not_in_phase'
    if not observed or not label_known:return 'unresolved_or_masked'
    if reachable is not True:return 'supply_or_unresolved'
    if node=='S2' and parent_exact is not True:return 'upstream_or_unresolved'
    if outcome=='protocol_error':return 'model_protocol_error'
    if node=='P' and outcome=='rank_2_or_3':return 'rank_improvement'
    check(outcome in ('hard','easy'),'unknown decision outcome')
    return 'node_error' if outcome=='hard' else 'retention'

def stage_roster(stage,cfg,rows,*,policy_vector,env,seed):
    """Mix only eligible, current-release node decisions; group by recording before batching.
    Returns candidate roster (not a proof of actor suitability or an on-policy corpus).
    """
    import hashlib
    indexed={}; seen=set(); counts=Counter()
    for row in rows:
        check(row['split']==cfg['mining_split']=='TRAIN' and row['env']==env and
              row['policy_vector']==policy_vector,'foreign release or split')
        status=disposition(stage,cfg,row['node'],**row['facts']);counts[(row['node'],status)]+=1
        key=(row['recording'],row['node'],row['state'])
        check(key not in seen,'duplicate scoped state: reconcile attempts first');seen.add(key)
        if status!='node_error':continue
        check(row['receipt'],'no immutable source')
        indexed.setdefault(row['recording'],[]).append((row['node'],row['state'],row['receipt']))
    return [(rid,sorted(indexed[rid])) for rid in sorted(indexed,key=lambda x:(hashlib.sha256((seed+'\0'+x).encode()).digest(),x))],counts


def recording_batches(roster, width, by_node=None):
    if by_node is None:
        return [roster[i:i+width] for i in range(0,len(roster),width)]
    check(isinstance(by_node,dict) and by_node and
          all(type(n) is int and n>0 for n in by_node.values()) and
          sum(by_node.values())==width,'node quotas must sum to the recording package width')
    lanes={node:[] for node in by_node}
    for rid,decisions in roster:
        nodes={item[0] for item in decisions}
        check(len(nodes)==1 and nodes<=lanes.keys(),
              'fixed node quotas require disjoint recording pools')
        lanes[next(iter(nodes))].append((rid,decisions))
    counts={len(lanes[node])//n for node,n in by_node.items()}
    check(len(counts)==1 and next(iter(counts))>0 and
          all(len(lanes[node])%n==0 for node,n in by_node.items()),
          'reserved node populations do not fill the same number of packages')
    return [[item for node,n in sorted(by_node.items()) for item in lanes[node][i*n:(i+1)*n]]
            for i in range(next(iter(counts)))]


def generation_slots(roster,distinct_recordings,bindings,*,recordings_by_node=None):
    """Map selected mining receipts to real scheduled groups before opening generation."""
    from finite_groups import identity
    check(type(distinct_recordings) is int and distinct_recordings>0,'invalid package width')
    check(roster and len({rid for rid,_ in roster})==len(roster),'ambiguous recording roster')
    by_state={}
    for native_group, row in bindings.items():
        key=row['mining_state']
        check(isinstance(native_group,str) and native_group and key not in by_state,'ambiguous native group')
        by_state[key]=(native_group,row)
    slots=[]
    for batch in recording_batches(roster,distinct_recordings,recordings_by_node):
        slot=[]
        for rid,decisions in batch:
            check(decisions,'empty selected recording')
            audio=None
            for node,state,receipt in decisions:
                group,row=by_state.pop(identity([rid,node,state,receipt]))
                check(row['binding']['recording_ref']==rid and row['binding']['node']==node
                      and (audio is None or audio==row['audio_sha256']),'changed selected input')
                audio=row['audio_sha256']
                slot.append(dict(node=node,recording=audio,group=group))
        slots.append(slot)
    check(not by_state,'unused native draws')
    return slots
