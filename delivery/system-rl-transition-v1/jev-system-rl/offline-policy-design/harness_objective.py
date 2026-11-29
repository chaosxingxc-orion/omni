"""CPU objective routing. Reading a TRAIN label does not authorize changing the online DAG."""
from collections import Counter
from reward_kernel import check,components,score


def s1_training_state(online, labels, output, config):
    """For the S1 unit, return only what that decision can learn under the harness."""
    check(labels is not None,'unknown labels: mask, do not train as empty')
    check(config['trainable_calls']==['S1'] and config['required_descendants']==[],
          'local S1 must not require a descendant decision')
    parts=components('S1',config,online,labels,output)
    g=set(labels['present_types']);p=set(output['present_types'])
    return dict(scope='S1',supervision='observed_fold_types',gold_missed=sorted(g-p),
                extra_predictions=sorted(p-g),reward=score(parts,config['reward']),
                trainable_calls=config['trainable_calls'],required_descendants=config['required_descendants'],terminal_joint=None)


def terminal_unreachable(gold_entities, remaining_sources, *, annotation_complete, closure_verified,
                         d_can_only_select_supplied, scorer_requires_all_gold, model_failure=False):
    """Prove only failure of joint exact. Inputs are exhaustive *upper bounds* on
    remaining evidence counts incl. default/parallel routes, not a partial snapshot.
    A learner cannot set these flags based on an S1 prediction or a missing log.
    """
    if not (annotation_complete and closure_verified and d_can_only_select_supplied
            and scorer_requires_all_gold) or model_failure:return None
    check(all(isinstance(t,str) and isinstance(v,str) for t,v in gold_entities),'unknown required slot value')
    available=Counter()
    for source in remaining_sources:
        check(all(isinstance(k,tuple) and len(k)==2 and type(v)==int and v>=0
                  for k,v in source.items()),'invalid evidence inventory')
        available.update(source)
    return 0 if Counter(gold_entities)-available else None


def d_action_reachable(online, labels):
    """Necessary D training admission: frozen supply contains every required occurrence."""
    if not isinstance(labels,dict) or labels.get('joint_labels_observable') is not True:
        return False
    candidates=online.get('actual_candidates')
    if not isinstance(candidates,list) or not all(isinstance(x,str) for x in candidates):
        return False
    if len(set(candidates))!=len(candidates) or labels.get('intent') not in candidates:
        return False
    counts=[]
    for slots in (online.get('actual_slot_values'),labels.get('slots')):
        if not isinstance(slots,dict) or not all(isinstance(k,str) and isinstance(v,list)
            and all(x is None or isinstance(x,str) and x for x in v) for k,v in slots.items()):
            return False
        counts.append(Counter((k,x) for k,vs in slots.items() for x in vs if x is not None))
    available,required=counts
    return not (required-available)
