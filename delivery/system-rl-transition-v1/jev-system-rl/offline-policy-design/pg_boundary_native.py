"""Verify original native capture and score D/system acceptance on official TRAIN."""
import base64
from collections import Counter
import hashlib
import json
from pathlib import Path

from finite_groups import identity
from reward_kernel import check


TERMINAL_SCOPES = {'D', 'system'}
OBSERVED_UPSTREAM_FAILURES = {'protocol_error', 'incomplete', 'partial'}


def verify_call(item, expected, sample_id, episode_id, run_id, read):
    """Recheck the sealed response bytes, including the actual vLLM activation."""
    packet, reply, envelope = (item[k] for k in ('packet', 'reply', 'envelope'))
    wire, intent, response = (read(envelope[k]) for k in ('wire_ref', 'intent_ref', 'response_ref'))
    rid, stage = packet['request_id'], packet['stage']
    capture = packet['fresh_capture_identity']
    check(envelope==reply['native_envelope'] and reply['synthetic'] is False
          and envelope['wire_identity_policy']=='original-stage-canonical-json-sha256-v1'
          and intent['schema']=='saea-contact-intent-v1' and response['schema']=='saea-contact-response-v1'
          and intent['identity']==response['identity']
          and capture['split']=='TRAIN' and capture['episode_id']==episode_id and capture['run_id']==run_id
          and packet['sample_id']==sample_id and capture['query_id']==sample_id and capture['node']==stage
          and intent['identity']['run_id']==run_id and intent['identity']['attempt_id']==episode_id
          and intent['payload']['sample_id']==sample_id and intent['payload']['stage']==stage
          and intent['payload']['version']==packet['version']
          and intent['payload']['request_id']==intent['request_id']==envelope['request_id']==response['request_id']==rid
          and identity(intent['payload'])==intent['request_sha256']==response['request_sha256']
          and stage==envelope['stage'] and response['intent_sha256']==envelope['intent_ref']['sha256']
          and wire==packet['wire'] and identity(wire)==packet['wire_sha256']==intent['payload']['wire_sha256']
          and reply['wire_sha256']==packet['wire_sha256'], 'foreign native boundary request')
    raw = base64.b64decode(response['response_b64'], validate=True)
    check(hashlib.sha256(raw).hexdigest()==reply['response_sha256']==response['response_sha256'],
          'boundary response bytes changed')
    native = json.loads(raw)
    choice, = native['choices']
    text = choice['message'].get('content')
    if text is None and choice['finish_reason'] in ('length','content_filter'):
        text = ''
    check(isinstance(text,str) and text==item['raw_output']==reply['text']
          and choice['finish_reason']==reply['finish_reason'] and native['model']==wire['model']
          and native['omni_sampling_activation']==item['sampling_activation'] and
          item['sampling_activation'] in expected, 'boundary response lacks its registered loaded adapter')
    return rid


def witnessed_lane_activations(descriptor, policy, read):
    endpoint = read(descriptor['endpoint_ref'])
    check(endpoint['schema']=='continuous-training-endpoints-v1' and endpoint['fixture'] is False and
          endpoint['passed'] is True and endpoint['policy_version']==policy['version'] and
          endpoint['asset_manifest_ref']==policy['asset_manifest_ref'] and
          endpoint['model']==policy['model'] and endpoint['thinking'] is False,
          'foreign boundary endpoint')
    active = []
    for lane_ref in endpoint['lanes'].values():
        activation_ref = read(lane_ref)['activation_ref']
        a = read(activation_ref)
        check(a['fixture'] is a['base'] is False and a['policy_version']==policy['version']
              and a['weights_ref']['sha256']==policy['weight'] and
              type(a['adapter_id']) is int and a['adapter_id']>0, 'foreign boundary activation receipt')
        active.append(dict(activation_sha256=activation_ref['sha256'],adapter_id=a['adapter_id'],
                           policy_version=a['policy_version'],adapter_sha256=policy['weight']))
    check(active,'missing activated boundary lane')
    return active


def score_episode(scope, roster, recording, window, *, read, scorer, gold_row):
    from pathlib import Path

    if window is None:
        return None
    cfg, selected, draws, active, policy, inventory = window
    draw = draws[recording]
    bound_path = Path(cfg['output_root'])/'groups'/str(draw['draw_index'])/'episode-0'/'GENERATED.json'
    episode_ref = inventory['files'][str(bound_path.relative_to(inventory['cohort_root']))]
    episode = read(episode_ref)
    entry = episode['boundary']
    row, source = gold_row(recording)
    condition = roster['recordings'][recording]
    context = episode['boundary_context']
    context_digest = hashlib.sha256(json.dumps(context,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    check(episode['synthetic'] is False and episode['replicate']==0
          and episode_ref['path']==str(bound_path) and episode['episode_id']==draw['group_id']+':e0'
          and draw['record']['sample_id']==entry['sample_id']
          and context['scope']==scope and context['recording']==recording and context_digest==condition
          and entry==dict(scope=scope,condition=condition,recording=recording,
                          source_record_sha256=source['source_record_sha256'],sample_id=entry['sample_id'])
          and source['reference_id']==recording,'boundary inputs or official TRAIN identity changed')
    by_stage = {}
    seen = set()
    for item in episode['calls']:
        rid = verify_call(item,active,entry['sample_id'],episode['episode_id'],selected['version'],read)
        check(rid not in seen,'duplicate request in boundary episode')
        seen.add(rid)
        stage = item['packet']['stage']
        by_stage.setdefault(stage,[]).append(item)
    roots = ('D',) if scope=='D' else ('P','S1')
    root_wires = []
    for stage in roots:
        for item in by_stage.get(stage,()):
            original = item['packet']['original_packet']
            check(identity(original['wire'])==original['wire_sha256'], 'original boundary wire changed')
            root_wires.append([stage,original['wire_sha256']])
    check(sorted(root_wires)==context['root_wires'],'boundary roots differ from the registered input')
    if scope=='D':
        check(root_wires==[['D',context['wire']]] and len(context['frozen_source'])==64
              and by_stage['D'][0]['packet']['wire_sha256']==context['sampled_wire'],
              'wrong frozen D source')
    check(set(by_stage)<=({'D'} if scope=='D' else {'P','S1','S2','D'})
          and len(by_stage.get('D',[]))<=1,'boundary captured the wrong task')
    if scope=='system':
        check(len(by_stage.get('P',[]))==1 and by_stage.get('S1'),'missing native system roots')
    if by_stage.get('D'):
        final, = by_stage['D']
        outcome = final['business_outcome']
        if outcome['model_failure']:
            prediction = dict(status='protocol_error',answer=None)
        elif outcome.get('answer') is not None and final['reply']['finish_reason']=='stop':
            prediction = dict(status='valid',answer=outcome['answer'])
        else:
            return None
    elif scope=='system' and any(
            item['business_outcome']['model_failure']
            or item['business_outcome']['status'] in OBSERVED_UPSTREAM_FAILURES
            for items in by_stage.values() for item in items):
        # Original P/S parsers report typed failure statuses without the D
        # parser's boolean flag. A drained observed rejection is a scored
        # system failure; a missing reply is still unresolved.
        prediction = dict(status='protocol_error',answer=None)
    else:
        return None
    gold = scorer.gold(row)
    try:
        answer, valid = scorer.answer(prediction)
    except (ValueError, KeyError, TypeError):
        return None
    if valid != (prediction['status']=='valid'):
        return None
    counts = scorer.contribution(gold,prediction)
    intent = int(valid and bool(counts['scenario_action_exact']))
    def entities(record):
        return Counter((e['type'],e['filler']) for e in record['entities'])
    result = dict(condition=condition, policy=policy['decision_identity'], receipt_identity=episode_ref['sha256'],
                official_scorer=roster['official_scorer'],
                metrics=dict(recording_joint_exact=int(intent and entities(gold)==entities(answer)),
                             intent_accuracy=intent,valid_answer_rate=int(valid)),
                counts={basis:{k:counts[basis+'_'+k] for k in ('tp','fp','fn')}
                        for basis in ('slu_f1_word','slu_f1_char')})
    if scope=='D':
        result['effective_wire'] = final['packet']['wire_sha256']
    return result


def terminal_pairs(rosters, recorded, policies, *, read, scorer, gold_row, official_ref):
    check(set(rosters)==set(recorded)<=TERMINAL_SCOPES and set(policies)=={'anchor','candidate'},
          'missing or extra paired boundary scope')
    # Pin all three official scoring components, not just the wrapper.
    scorer_identity = identity([r['sha256'] for r in
                                (scorer.scorer_pin,scorer.scoring_pin,scorer.loader_pin)])
    result = {}
    for scope, roster in rosters.items():
        arms = recorded[scope]
        check(roster['official_scorer']==scorer_identity and set(arms)==set(policies), 'wrong boundary scorer or arms')
        windows = {arm:load_reservation(scope,read(descriptor) if 'path' in descriptor else descriptor,
                                       policy,roster,official_ref,read)
                   if descriptor is not None else None
                   for arm,policy in policies.items() for descriptor in [arms[arm]]}
        result[scope] = [
            dict(recording=key,condition=condition,**{
                arm:score_episode(scope,roster,key,window,read=read,scorer=scorer,gold_row=gold_row)
                for arm,window in windows.items()})
            for key,condition in sorted(roster['recordings'].items())]
        if scope=='D':
            check(all(row['anchor'] is None or row['candidate'] is None or
                      row['anchor']['effective_wire']==row['candidate']['effective_wire']
                      for row in result[scope]), 'paired D evaluated different effective requests')
    return result


def terminal_projection(outcome_ref, *, read):
    """Enumerate the immutable per-arm evidence needed by the paired scorer."""
    members = {}

    def add(ref):
        path = Path(ref['path'])
        check(path.is_absolute() and str(path)==ref['path'] and '..' not in path.parts,
              'noncanonical boundary evidence path')
        if path not in members:
            members[path] = (ref, read(ref))
        check(members[path][0]==ref, 'conflicting boundary evidence pins')
        return members[path][1]

    result = add(outcome_ref)
    prepared = add(result['prepared_ref'])
    cfg = add(prepared['input'])
    selected = add(prepared['selected'])
    add(prepared['boundary_inputs_ref'])
    scope = cfg['capture']['native_boundary_scope']
    closed = add(result['closure_ref'])
    inventory = add(result['generation_inventory_ref'])
    generation = add(closed['generation_closed_ref'])
    check(scope in TERMINAL_SCOPES and closed['terminal_verified'] is True
          and closed['unknown_requests']==0 and inventory['closed'] is True
          and inventory['cohort_root']==cfg['output_root']
          and inventory['generation_closed_ref']==closed['generation_closed_ref']
          and generation['selected_cohort_ref']==prepared['selected']
          and selected['training_ready'] is False and selected['synthetic_fixture'] is False,
          'only a drained native boundary may be projected')
    add(cfg['capture']['official_source_config_ref'])
    policy = add(cfg['policy']['current_ref'])
    add(policy['asset_manifest_ref'])
    if 'publication_ref' in policy:
        add(policy['publication_ref'])
    endpoint = add(result['endpoint_ref'])
    check(cfg['capture']['endpoint_policy_ref']==result['endpoint_ref'], 'conflicting boundary endpoint')
    for lane in endpoint['lanes'].values():
        add(add(lane)['activation_ref'])
    root = Path(inventory['cohort_root'])
    for draw in selected['draws']:
        index = draw['draw_index']
        check(type(index) is int and index>=0, 'invalid boundary draw')
        rel = Path('groups')/str(index)/'episode-0'/'GENERATED.json'
        ref = inventory['files'][str(rel)]
        check(Path(ref['path'])==root/rel, 'boundary episode redirected')
        for item in add(ref)['calls']:
            for key in ('wire_ref','intent_ref','response_ref'):
                pin = item['envelope'][key]
                check(Path(pin['path']).is_relative_to(root), 'boundary journal outside closed cohort')
                add(pin)
    return [ref for ref,_ in members.values()]


def load_reservation(scope, descriptor, policy, roster, official_ref, read):
    prepared = read(descriptor['prepared_ref'])
    cfg, selected = (read(prepared[k]) for k in ('input','selected'))
    closure = read(descriptor['closure_ref'])
    closed = read(closure['generation_closed_ref'])
    inventory = read(descriptor['generation_inventory_ref'])
    input_ref = prepared['boundary_inputs_ref']
    inputs = read(input_ref)
    draws = {d['record']['recording_ref_id']:d for d in selected['draws']}
    def source_members(ref):
        return {key:value for key,value in read(ref).items() if key!='index_cache_root'}
    check(len(draws)==len(selected['draws']) and set(draws)==set(roster['recordings']) and
          {d['group_id'] for d in draws.values()}==set(closed['groups']) and
          len({d['draw_index'] for d in draws.values()})==len(draws) and
          all(type(d['draw_index']) is int and d['draw_index']>=0 for d in draws.values()) and
          cfg['capture']['native_boundary_scope']==scope and
          cfg['capture']['endpoint_policy_ref']==descriptor['endpoint_ref'] and
          source_members(cfg['capture']['official_source_config_ref'])==source_members(official_ref) and
          cfg['policy']['current_ref']==policy['policy_ref'] and selected['policy']==cfg['policy'] and
          selected['synthetic_fixture'] is False and selected['training_ready'] is False and
          closure['terminal_verified'] is True and closure['unknown_requests']==0 and
          inventory['closed'] is True and inventory['cohort_root']==cfg['output_root'] and
          inventory['generation_closed_ref']==closure['generation_closed_ref'] and
          inventory['files']['INPUT.json']==prepared['input'] and
          inventory['files']['SELECTED.json']==prepared['selected'] and
          inventory['files']['BOUNDARY-INPUTS.json']==input_ref and
          inputs==dict(scope=scope,selected_ref=prepared['selected'],recordings=roster['recordings']) and
          closed['selected_cohort_ref']==prepared['selected'] and closed['training_ready'] is False,
          'terminal arm not bound to a closed native TRAIN evaluation reservation')
    return cfg, selected, draws, witnessed_lane_activations(descriptor,policy,read), policy, inventory
