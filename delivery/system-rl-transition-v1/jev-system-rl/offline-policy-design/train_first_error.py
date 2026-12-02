"""Official TRAIN predicates and the compact first-error recording receipt."""
from collections import Counter
from pathlib import Path

from finite_groups import identity
from reward_kernel import check


def validate(config):
    check(isinstance(config,dict) and set(config)=={'p_max_rank'}
          and type(config['p_max_rank']) is int and 1<=config['p_max_rank']<=3,
          'TRAIN first-error requires a target P rank between 1 and 3')
    return config


def mentions(slots):
    return Counter((typ,value) for typ,values in slots.items() for value in values)


def judge(node, online, output, labels, config):
    if labels is None:
        return 'missing_label'
    valid = output['terminal']=='valid_final'
    if node=='P':
        gold=labels.get('intent')
        if not gold:return 'missing_label'
        if gold not in online['retrieved_candidates']:return 'unreachable'
        correct=gold in output['selected'][:config['p_max_rank']]
    elif node=='S1':
        correct=set(output['present_types'])==set(labels['present_types'])
    elif node=='S2':
        if not all(labels['value_annotation_mask'].values()):return 'missing_label'
        correct=mentions(output['slots'])==mentions(labels['slots'])
    else:
        check(node=='D','unknown first-error stage')
        gold=labels['intent']
        if gold not in online['actual_candidates'] or mentions(labels['slots'])-mentions(online['actual_slot_values']):
            return 'unreachable'
        correct=output['intent']==gold and mentions(output['slots'])==mentions(labels['slots'])
    return 'pass' if valid and correct else 'mismatch'


def marker(root, sample_id, recording):
    return Path(root)/'first-error'/(identity([sample_id,recording])+'.json')


def outcome(calls, classify, *, reached_d):
    """Peers already admitted at the same frontier may both be wrong."""
    failures=[]
    blocked=[]
    for call in calls:
        packet=call['packet']
        status=classify(call)
        if status=='pass':continue
        site=dict(node=packet['stage'], branch=packet['branch'], request=packet['request_id'],
                  original_wire=packet.get('original_packet',packet)['wire_sha256'],
                  response=call['reply']['response_sha256'])
        if status=='mismatch':
            failures.append(site)
        else:
            blocked.append(dict(site,reason=status))
    order=lambda site:(site['node'],site['branch'],site['request'])
    return dict(status='mismatch' if failures else 'blocked' if blocked or not reached_d else 'pass',
                failures=sorted(failures,key=order),blocked=sorted(blocked,key=order))


def select(sessions, sample, policy, config, scope, read, pin):
    """Only closed, current-policy outcomes can select a specific training site."""
    for session in sessions:
        root=Path(session['capture_root'])
        path=marker(root,sample['sample_id'],sample['reference_id'])
        if not path.is_file():continue
        check(path==path.resolve(),'redirected first-error receipt')
        ref=pin(path)
        receipt=read(ref)
        check(receipt['schema']=='omni-first-error-v1' and receipt['split']==sample['split']=='TRAIN'
              and receipt['sample_id']==sample['sample_id'] and receipt['recording']==sample['reference_id']
              and receipt['annotation']==sample['source_record_sha256'] and receipt['policy']==policy
              and receipt['rule']==config and receipt['run']==session['run_id']
              and receipt['endpoint']==session['endpoint_ref'],'foreign first-error sample, goal or policy')
        ep=Path(receipt['episode']['path']).parent
        check(ep.parent.parent==root/'groups' and ep.name=='episode-0' and ep==ep.resolve()
              and receipt['episode']['path']==str(ep/'GENERATED.json'),'first-error episode outside registered recording')
        sites=[s for s in receipt['result']['failures'] if s['node']==scope]
        if sites:
            episode=read(receipt['episode'])
            check(not episode['synthetic'] and episode['first_error']==receipt['result']
                  and episode['annotation_sha256']==receipt['annotation'], 'first-error evidence drift')
            calls={x['packet']['request_id']:x for x in episode['calls']}
            qualified=[]
            observed_policy=read(policy)
            for site in sites:
                item=calls[site['request']]
                packet=item['packet']
                check(packet['fresh_capture_identity']['run_id']==receipt['run']
                      and packet['sample_id']==sample['sample_id'] and packet['stage']==scope
                      and item['sampling_activation']['policy_version']==observed_policy['version']
                      and packet['branch']==site['branch'] and item['reply']['response_sha256']==site['response']
                      and packet.get('original_packet',packet)['wire_sha256']==site['original_wire'],
                      'first-error evidence points to another model call')
                qualified.append(dict(site,observed_text=item['raw_output']
                                      if item['reply']['finish_reason']=='stop' else None))
            sites=qualified
        return dict(ref=ref,sites=sites,episode=ep)
    return None
