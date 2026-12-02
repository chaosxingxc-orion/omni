"""Write the fitted-policy gate from measured local scores and terminal pairs."""
import argparse
import math
from collections import defaultdict
from pathlib import Path

from compile_fresh_generation import release_ref
from finite_groups import identity
from package_flow import Flow, put
from package_roles import pinned, require_local
from pg_producer import checked_scores, score_header, verified_material
from pg_scoring_policy import fitted_assets
from recording_identity import fit_recording_refs, official_recording_refs, validate_terminal_roster
from reward_kernel import check, components

GUARDS = {
    'P': ('gold_rank_utility', 'top3_coverage', None),
    'S1': ('fold_type_fbeta', 'annotated_type_recall', 'empty_fold_false_positive_rate'),
    'S2': ('supplied_value_multiset_f1', 'nonempty_value_recall', 'empty_branch_false_fill_rate'),
}


def seal_terminal_roster(plan, root, scope):
    """Bind prepared native inputs and the official scorer before dispatch."""
    from pg_materialize_shard import official_scorer

    require_local(root,plan['storage_budget_bytes'])
    evaluation = plan['terminal_evaluation']
    prepared = pinned(evaluation['prepared_roster_sources'][scope])
    cfg, selected, inputs = (pinned(prepared[k]) for k in ('input','selected','boundary_inputs_ref'))
    check(scope in ('D','system') and cfg['capture']['native_boundary_scope']==scope==inputs['scope']
          and selected['synthetic_fixture'] is selected['training_ready'] is False
          and inputs['selected_ref']==prepared['selected']
          and len(inputs['recordings'])==len(selected['draws'])
          and set(inputs['recordings'])=={d['record']['recording_ref_id'] for d in selected['draws']}
          and all(d['record']['split']=='TRAIN' for d in selected['draws']),
          'terminal roster must use a prepared official TRAIN window')
    roster = dict(recordings=inputs['recordings'], fit_identity={
        k: plan[k] for k in ('generation_ref','fit_source_bindings_ref','fit_source_index_mirrors') if k in plan
    })
    validate_terminal_roster(roster, pinned)
    scorer = official_scorer(evaluation,root,{})
    scorer_id = identity([ref['sha256'] for ref in
                          (scorer.scorer_pin,scorer.scoring_pin,scorer.loader_pin)])
    path = root/(scope+'-TERMINAL-ROSTER.json')
    put(path,dict(roster,official_scorer=scorer_id))
    return release_ref(path)


def metric_vectors(node, profile, raw):
    primary, positive, empty = GUARDS[node]
    values = [components(node, profile['tasks'][node], raw['online'], raw['labels'], action['output'])
              for action in raw['events']]
    if node == 'P':
        return {primary: [a['rank'] for a in values], positive: [a['coverage'] for a in values]}
    vectors = {primary: [a['primary'] for a in values]}
    if values[0]['positive_recall'] is not None:
        vectors[positive] = [a['positive_recall'] for a in values]
    else:
        vectors[empty] = [1 - a['empty_correct'] for a in values]
    return vectors


def panel_conditions(flow, bindings, objective, profile, fit_recordings, weights, read_ref,
                     index_mirrors=None):
    check(flow.g['supply']=='teacher_forced' and identity(bindings)==flow.g['source_digest']
          and flow.g['contract']==identity([objective,profile]), 'boundary panel binding changed')
    roster = {}
    conditions = []
    recording_refs = official_recording_refs(flow.g, read_ref, bindings=bindings, index_mirrors=index_mirrors)
    for node in flow.g['nodes']:
        primary, positive, empty = GUARDS[node]
        task = objective['tasks'][node]
        check(task['primary']==primary and set(task.get('guards') or [task['guard']])==
              ({positive,empty} if empty else {positive}), 'objective differs from panel metrics')
        roster[node] = dict(weights={}, states=defaultdict(list), official_recording_refs={},
                            metric_conditions={k:[] for k in (primary,positive,empty) if k})
    seen = set()
    for slot in flow.g['slots']:
        for member in slot:
            node, recording, group = (member[k] for k in ('node','recording','group'))
            official_ref = recording_refs[recording]
            check(official_ref not in fit_recordings, 'acceptance recording overlaps fitted official TRAIN recordings')
            binding = bindings[group]
            raw = verified_material(read_ref,member,binding,flow.g)
            condition = raw['condition']
            check((node,official_ref,condition) not in seen, 'duplicate boundary condition')
            seen.add((node,official_ref,condition))
            events = [identity(event['tokens']) for event in raw['events']]
            check(events and len(set(events))==len(events), 'non-disjoint boundary events')
            utilities = metric_vectors(node,profile,raw)
            entry = roster[node]
            entry['official_recording_refs'][recording] = official_ref
            weight = weights[node][recording]
            check(type(weight) in (int,float) and math.isfinite(weight) and weight>0, 'invalid boundary weight')
            entry['weights'][recording] = weight
            state = dict(condition=condition,complete_event_ids=events)
            entry['states'][recording].append(state)
            for metric in utilities:
                entry['metric_conditions'][metric].append([recording,condition])
            header = score_header(dict(raw,node=node),binding,flow.g)
            conditions.append((group,node,recording,state,utilities,header,[len(e['tokens']) for e in raw['events']]))
    check(all(set(weights[node])==roster[node]['weights'].keys() for node in roster),
          'prepared panel does not cover all registered weights')
    return roster, conditions


def measured_rows(conditions, arms, errors, read_tables):
    rows = []
    for group,node,recording,state,utilities,header,lengths in conditions:
        values = {}
        for arm, policy in arms.items():
            scores = checked_scores(read_tables(arm,group),dict(header,anchor=policy),lengths)
            values[arm] = [math.exp(math.fsum(seq)) for seq in scores]
        error = errors[node]
        check(set(error)=={'gain','kl'} and all(type(e) in (int,float) and math.isfinite(e) and e>=0
              for e in error.values()), 'boundary numerical error must be configured')
        rows.append(dict(state,scope=node,recording=recording,utilities=utilities,
                         anchor_mass=values['anchor'],fitted_mass=values['candidate'],
                         gain_error_upper=dict.fromkeys(utilities,error['gain']),kl_error_upper=error['kl']))
    return rows


def write_boundary(plan, root, *, roster_only=False, read_ref=pinned):
    check(plan['schema']=='omni-native-pg-boundary-plan-v1', 'expected a configured boundary panel')
    require_local(root,plan['storage_budget_bytes'])
    generation, objective, profile = (read_ref(plan[k+'_ref']) for k in
        ('generation','objective','profile'))
    scopes = plan['scopes']
    local = set(scopes) - {'D','system'}
    check(len(scopes)==len(set(scopes))>0 and scopes==generation['nodes']
          and local==set(plan['weights']) and generation['supply']=='teacher_forced'
          and generation['contract']==identity([objective,profile]),
          'boundary plan differs from the fitted generation')
    fit_recordings = fit_recording_refs(generation, plan, read_ref)
    by_node, conditions = {}, []
    if local:
        panel, bindings = (read_ref(plan[k+'_ref']) for k in ('panel_generation','panel_bindings'))
        flow = Flow(panel)
        check(set(panel['nodes'])==local and panel['run']!=generation['run']
              and all(panel[k]==generation[k] for k in ('anchor','contract','environment_digest',
                  'upstream_vector_digest','native_verifier','anchor_scorer','completion_tokens_by_node','supply')),
              'boundary panel and fitted generation refer to different scientific inputs')
        by_node, conditions = panel_conditions(flow,bindings,objective,profile,fit_recordings,plan['weights'],read_ref,
                                               plan.get('panel_source_index_mirrors'))
    else:
        check(all(plan.get(k) is None for k in ('panel_generation_ref','panel_bindings_ref','score_runs')),
              'terminal-only adoption must not consume local scoring runs')
    terminal = set(scopes) - local
    check(set(plan.get('terminal_rosters',{}))==terminal, 'missing or extra terminal population')
    for node in sorted(terminal):
        roster = read_ref(plan['terminal_rosters'][node])
        check(isinstance(roster['recordings'],dict) and roster['recordings']
              and all(isinstance(s,str) and len(s)==64 for s in roster['recordings'].values())
              and isinstance(roster['official_scorer'],str) and len(roster['official_scorer'])==64,
              'incomplete terminal roster')
        validate_terminal_roster(roster, read_ref, expected_generation=plan['generation_ref'], fit_refs=fit_recordings)
        by_node[node] = roster
    roster_path = root/'ACCEPTANCE-ROSTER.json'
    put(roster_path,dict(split='TRAIN',scope=scopes,by_node=by_node))
    roster_ref = release_ref(roster_path)
    if roster_only:
        return dict(acceptance_roster_ref=roster_ref)
    candidate_ref = plan['candidate_policy_ref']
    candidate = read_ref(candidate_ref)
    pub = read_ref(candidate['publication_ref'])
    assets = fitted_assets(candidate,pub,read_ref(candidate['asset_manifest_ref']),
                           model=profile['model_inputs']['serving_model'])
    check(pub['status']=='candidate_for_updated_parity'
          and pub['scientific_contract']['generation']==identity(generation)
          and pub['scientific_contract']['anchor']==generation['anchor']
          and pub['scientific_contract']['phase']['nodes']==scopes, 'candidate differs from the registered fit')
    rows = []
    if local:
        arms = dict(anchor=generation['anchor'],candidate=candidate_ref['sha256'])
        roots = {arm:Path(plan['score_runs'][arm]) for arm in arms}
        for arm,path in roots.items():
            check(path.is_absolute() and path==path.resolve() and path.is_dir(), 'unbound boundary score run')
            receipt = pinned(release_ref(path/'anchor-receipts/END.json'))
            expected = dict(schema='omni-anchor-scoring-end-v1',generation=flow.key,anchor=panel['anchor'],
                            packages=len(panel['slots']),optimizer_updates=0,generated_tokens=0)
            if arm=='candidate' or panel['generation']>0:
                expected['scored_policy'] = arms[arm]
            check(receipt==expected, 'boundary scorer did not finish with the registered weights')
        def read_table(arm,group):
            subdir = 'fitted-scores' if arm=='candidate' else 'anchor-scores'
            return pinned(release_ref(roots[arm]/subdir/flow.key/(group+'.json')))
        rows = measured_rows(conditions,arms,plan['numerical_error_by_node'],read_table)
    scores = dict(schema='fitted-policy-boundary-v1',source='measured_fitted_weights',
                  candidate_weights_sha256=assets['adapter_model.safetensors']['sha256'],
                  candidate=candidate['version'],checkpoint_sha256=pub['checkpoint_ref']['sha256'],
                  roster_sha256=roster_ref['sha256'],anchor=generation['anchor'],
                  environment_digest=generation['environment_digest'],upstream_vector_digest=generation['upstream_vector_digest'],
                  rows=rows)
    path = root/'FITTED-SCORES.json'
    put(path,scores)
    result = dict(acceptance_roster_ref=roster_ref,fitted_scores_ref=release_ref(path))
    if terminal and plan.get('terminal_evaluation'):
        paired = native_pairs(plan,root,generation,profile,candidate,assets,
                              {node:by_node[node] for node in terminal},read_ref)
        if all(row[arm] is not None for rows in paired.values() for row in rows
               for arm in ('anchor','candidate')):
            path = root/'PAIRED-SYSTEM-SCORES.json'
            put(path,dict({k:v for k,v in scores.items() if k not in ('schema','source','rows')},
                          schema='omni-native-paired-boundary-v1',source='native_business_decisions',
                          by_scope=paired))
            result['paired_system_scores_ref'] = release_ref(path)
        else:
            result['pending_terminal_pairs'] = {
                scope:sum(any(row[arm] is None for arm in ('anchor','candidate')) for row in rows)
                for scope,rows in paired.items()
            }
    if 'adoption' in plan:
        # The caller binds the immutable archive and registered parent
        # endpoints. The existing adopter independently checks both.
        adoption = plan['adoption']
        check(set(adoption)=={'archive_complete_ref','archived_manifest_ref','parent_endpoints_refs'}
              and plan['parent_policy_ref']['sha256']==generation['anchor'],'invalid adoption bindings')
        path = root/'ADOPTION-EVIDENCE.json'
        evidence = dict(result,**adoption,generation_ref=plan['generation_ref'],
            objective_ref=plan['objective_ref'],profile_ref=plan['profile_ref'],
            parent_policy_ref=plan['parent_policy_ref'],registered_lanes=generation['registered_lanes'])
        evidence.update({k:plan[k] for k in ('fit_source_bindings_ref','fit_source_index_mirrors') if k in plan})
        if not terminal or 'paired_system_scores_ref' in result:
            put(path,evidence)
            result['finite_boundary_evidence_ref'] = release_ref(path)
    return result


def score_terminal_pairs(cfg,root,rosters,recorded,policies,read):
    from fresh_adapter import scope
    from pg_boundary_native import terminal_pairs
    from pg_materialize_shard import official_scorer

    scorer = official_scorer(cfg,root,{})
    official_ref = cfg['official_source_config_ref']
    with scope():
        from official import sources

        with sources(dict(capture=dict(official_source_config_ref=official_ref)),
                     index_cache_root=cfg['official_index_cache_root']) as (bound,_):
            return terminal_pairs(rosters,recorded,policies,read=read,scorer=scorer,gold_row=bound.row,
                                  official_ref=official_ref)


def native_pairs(plan,root,generation,profile,candidate,candidate_assets,rosters,read):

    parent_ref = plan['parent_policy_ref']
    parent = read(parent_ref)
    model = profile['model_inputs']['serving_model']
    check(parent_ref['sha256']==generation['anchor'] and parent['model']==candidate['model']==model
          and parent['thinking'] is False,'boundary evaluation changed the registered parent')
    parent_weight, = [a['sha256'] for a in parent['assets'] if Path(a['path']).name=='adapter_model.safetensors']
    candidate_weight = candidate_assets['adapter_model.safetensors']['sha256']
    check(parent_weight!=candidate_weight,'the two terminal arms must use different weights')
    policies = {}
    for arm,doc,ref,weight,decision in (
        ('anchor',parent,parent_ref,parent_weight,generation['anchor']),
        ('candidate',candidate,plan['candidate_policy_ref'],candidate_weight,candidate_weight),
    ):
        policies[arm] = dict(version=doc['version'],policy_ref=ref,weight=weight,
                             decision_identity=decision,model=doc['model'],asset_manifest_ref=doc['asset_manifest_ref'])
    cfg = plan['terminal_evaluation']
    return score_terminal_pairs(cfg,root,rosters,read(cfg['capture_outcomes_ref']),policies,read)


if __name__=='__main__':
    import json
    from multimodal_jev.local_config import load_config

    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--experiment',type=Path,required=True)
    cli.add_argument('--site',type=Path,required=True)
    operation = cli.add_mutually_exclusive_group()
    operation.add_argument('--roster-only',action='store_true')
    operation.add_argument('--seal-terminal-roster',choices=('D','system'))
    args = cli.parse_args()
    experiment,_ = load_config(args.experiment,args.site)
    plan = experiment['boundary_evaluation']
    root = Path(plan['output_root'])
    result = (seal_terminal_roster(plan,root,args.seal_terminal_roster) if args.seal_terminal_roster
              else write_boundary(plan,root,roster_only=args.roster_only))
    print(json.dumps(result,sort_keys=True))
