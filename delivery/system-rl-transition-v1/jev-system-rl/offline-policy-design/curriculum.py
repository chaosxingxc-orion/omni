"""Route observed TRAIN decisions. A failure label requires both an opportunity and evidence."""
from collections import Counter
from reward_kernel import check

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


def generation_slots(roster,distinct_recordings,bindings):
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
    for start in range(0,len(roster),distinct_recordings):
        slot=[]
        for rid,decisions in roster[start:start+distinct_recordings]:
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
