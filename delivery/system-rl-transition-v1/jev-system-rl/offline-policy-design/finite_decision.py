"""CPU generation-boundary gate; assess fitted probabilities and never send a service request."""
import math
from finite_groups import identity
from reward_kernel import check
from policy_bounds import bounds
from recording_identity import fit_recording_refs, validate_terminal_roster


def decide(pub, evidence, read):
    """References in evidence come from the registered evaluator/archiver, not queue messages."""
    contract=pub['scientific_contract']; ck=read(pub['checkpoint_ref'])
    check(contract.get('purpose')=='fresh_generation' and ck['contract']==contract and
          ck['kind']=='lora_training_state' and ck['recoverable'] is True and ck['step']==pub['step']>0,
          'only a fresh, recoverable fitted candidate can advance')
    g=read(evidence['generation_ref']);obj=read(evidence['objective_ref']);profile=read(evidence['profile_ref'])
    check(identity(g)==contract['generation'] and g['purpose']=='fresh_generation' and
          identity([obj,profile])==g['contract']==contract['objective'] and contract['anchor']==g['anchor'] and
          ck['clock']==pub['clock'] and ck['clock']['through']==len(g['slots'])-1 and
          ck['clock']['generation']==contract['generation'] and ck['clock']['successful_optimizer_steps']==ck['step'],
          'not at the registered generation boundary')
    rec=read(evidence['archive_complete_ref']); mref=evidence['archived_manifest_ref']
    manifest=read(mref)
    if rec.get('schema')=='permanent-closed-cas-v1':
        check(rec['graph_sha256']==mref['sha256'] and manifest['schema']=='closed-cas-v1'
              and manifest['closure']['return_sha256']==rec['watermark']
              and manifest['closure']['source_boot']==rec['intent']['source_boot'], 'foreign archived graph')
        members=manifest['files']
    else:
        check(rec['manifest_sha256']==mref['sha256'],'foreign archived manifest')
        members=manifest
    check(rec['intent']['run_id']==g['run'] and rec['intent']['full_checkpoint'] is True and
          rec['independent_file_and_parent_fsync'] is True and rec['source_authority_preserved'] is True and
          rec['client_boot']!=rec['intent']['source_boot']
          and pub['checkpoint_ref'] in members.values(),'no matching independent archive closure')
    roster=read(evidence['acceptance_roster_ref']);scores=read(evidence['fitted_scores_ref'])
    check(roster['split']=='TRAIN' and scores['schema']=='fitted-policy-boundary-v1' and
          scores['source']=='measured_fitted_weights' and scores['candidate_weights_sha256']==pub['assets'][0]['sha256'] and
          scores['roster_sha256']==evidence['acceptance_roster_ref']['sha256'] and
          scores['environment_digest']==g['environment_digest'] and scores['upstream_vector_digest']==g['upstream_vector_digest']
          and scores['anchor']==g['anchor'] and scores['candidate']==pub['artifact_version']
          and scores['checkpoint_sha256']==pub['checkpoint_ref']['sha256'],'foreign fitted scores')
    names=contract['phase']['nodes']; fit={s['recording'] for slot in g['slots'] for s in slot}
    check(roster['scope']==names and len(names)==len(set(names))>0,'wrong boundary scope')
    system_scopes=set(names)&{'D','system'}
    if g.get('supply')=='teacher_forced':
        official_fit = fit_recording_refs(g, evidence, read)
        check(set(roster['by_node'])==set(names), 'missing direct PG boundary population')
        for node in names:
            panel = roster['by_node'][node]
            if node in system_scopes:
                validate_terminal_roster(panel, read, expected_generation=evidence['generation_ref'], fit_refs=official_fit)
            else:
                refs = panel.get('official_recording_refs', {})
                check(refs.keys()==panel['weights'].keys() and len(set(refs.values()))==len(refs)
                      and all(isinstance(ref, str) and ref.strip() for ref in refs.values())
                      and not official_fit.intersection(refs.values()),
                      'local roster overlaps fitted official TRAIN recordings or has ambiguous identities')
        fit = set()
    if system_scopes:
        pair_ref=evidence.get('paired_system_scores_ref')
        if pair_ref is None:
            return dict(status='hold',reason='requires paired system metrics including official corpus counts')
        pairs=read(pair_ref)
        check(pairs['schema']=='omni-native-paired-boundary-v1' and pairs['source']=='native_business_decisions'
              and all(pairs[k]==scores[k] for k in ('candidate_weights_sha256','roster_sha256',
                  'environment_digest','upstream_vector_digest','anchor','candidate','checkpoint_sha256'))
              and set(pairs['by_scope'])==system_scopes and set(roster['by_node'])==set(names)
              and {v['scope'] for v in scores['rows']}==set(names)-system_scopes,
              'paired business outcomes differ from the registered generation or population')
        arms=dict(anchor=g['anchor'],candidate=pub['assets'][0]['sha256'])
        panels={n:judge_system(obj,roster['by_node'][n],pairs['by_scope'][n],fit,arms) for n in system_scopes}
        panels.update({n:judge_node(obj,n,roster['by_node'][n],[r for r in scores['rows'] if r['scope']==n],fit)
                       for n in names if n not in system_scopes})
        result=dict(status='accepted' if all(v['status']=='accepted' for v in panels.values()) else 'hold',by_node=panels)
    elif len(names)==1 and 'by_node' not in roster:
        result=judge_node(obj,names[0],roster,scores['rows'],fit)
    else:
        check(set(roster['by_node'])==set(names) and {r['scope'] for r in scores['rows']}==set(names),
              'missing mixed-node boundary population')
        checks={n:judge_node(obj,n,roster['by_node'][n],[r for r in scores['rows'] if r['scope']==n],fit) for n in names}
        result=dict(status='accepted' if all(v['status']=='accepted' for v in checks.values()) else 'hold',
                    by_node=checks)
    return dict(result,generation=contract['generation'],candidate=pub['artifact_version'])


def judge_system(obj, roster, rows, fit, arms):
    """Compare both native outcomes on the fixed, disjoint recording population."""
    recordings=roster['recordings']
    check(isinstance(recordings,dict) and recordings and not recordings.keys()&fit
          and all(isinstance(v,str) and v for v in recordings.values()), 'overlapping or invalid paired population')
    keys=[r['recording'] for r in rows]
    check(len(keys)==len(set(keys)) and set(keys)<=recordings.keys(), 'foreign or duplicate system outcome')
    metrics=('recording_joint_exact','intent_accuracy','valid_answer_rate')
    counts=('slu_f1_word','slu_f1_char')
    totals={arm:dict.fromkeys((*metrics,'tp','fp','fn'),0) for arm in ('anchor','candidate')}
    receipts={arm:set() for arm in totals}
    for row in rows:
        check(row['condition']==recordings[row['recording']], 'paired row changed its native input')
        for arm in totals:
            outcome=row[arm]
            if outcome is None:
                continue
            receipt=outcome['receipt_identity']
            check(outcome['condition']==row['condition'] and outcome['policy']==arms[arm]
                  and isinstance(receipt,str) and receipt and receipt not in receipts[arm]
                  and outcome['official_scorer']==roster['official_scorer']
                  and set(outcome['metrics'])==set(metrics) and set(outcome['counts'])==set(counts),
                  'unverified native paired outcome')
            receipts[arm].add(receipt)
            for k in metrics:
                v=outcome['metrics'][k]
                check(type(v) is int and v in (0,1), 'invalid per-record business metric')
                totals[arm][k]+=v
            check(outcome['metrics']['recording_joint_exact']<=outcome['metrics']['intent_accuracy']
                  <=outcome['metrics']['valid_answer_rate'], 'inconsistent native terminal metrics')
            for basis in counts:
                c=outcome['counts'][basis]
                # Official word/character distances contribute fractional FP and FN.
                check(set(c)=={'tp','fp','fn'} and all(type(v) in (int,float) and
                      0<=v and math.isfinite(v) for v in c.values()),
                      'invalid official SLU counts')
                for k,v in c.items():
                    totals[arm][k]+=v
    if len(keys)!=len(recordings) or any(row[arm] is None for row in rows for arm in totals):
        return dict(status='hold',reason='paired system evidence incomplete',recordings=len(recordings))
    primary=obj['tasks']['system']['primary'];guards=obj['tasks']['system']['guards']
    check(primary in metrics and set(guards)==(set(metrics)|{'official_corpus_slu_f1'})-{primary},
          'wrong paired system metric contract')
    def measures(total):
        tp,fp,fn=(total[k] for k in ('tp','fp','fn'))
        denom=2*tp+fp+fn
        return dict({k:total[k]/len(recordings) for k in metrics},official_corpus_slu_f1=2*tp/denom if denom else 0.)
    before,after=measures(totals['anchor']),measures(totals['candidate'])
    gains={k:after[k]-before[k] for k in after}
    limits=obj['gain']
    check(limits['strict_for_primary'] is True and all(type(limits[k]) in (int,float) and
          math.isfinite(limits[k]) and limits[k]>=0 for k in ('min_lower_gain','guard_margin')), 'invalid paired adoption limits')
    accepted=gains[primary]>limits['min_lower_gain'] and all(gains[k]>=-limits['guard_margin'] for k in guards)
    return dict(status='accepted' if accepted else 'hold',paired_metrics=dict(anchor=before,candidate=after),
                paired_gain=gains,recordings=len(recordings))


def judge_node(obj,node,roster,rows,fit):
    # The registered population is by recording. Folds/branches split their recording's
    # weight; an easy P improvement cannot buy acceptance for a regressing S1.
    weights=roster['weights'];states=roster['states']
    check(weights and set(states)==set(weights) and not weights.keys()&fit and
          all(type(w) in (float,int) and math.isfinite(w) and w>0 for w in weights.values()),
          'overlapping or invalid acceptance population')
    expected={}
    for rid,conditions in states.items():
        if isinstance(conditions,dict):conditions=[conditions]
        check(isinstance(conditions,list) and conditions,'missing registered condition')
        for state in conditions:
            key=(rid,state['condition'])
            check(key not in expected,'duplicate registered condition')
            expected[key]=(state,weights[rid]/len(conditions))
    check(len(rows)==len(expected) and {(r['recording'],r['condition']) for r in rows}==set(expected),
          'incomplete or duplicated scored conditions')
    task=obj['tasks'][node]; primary=task['primary'];guards=task.get('guards') or [task['guard']]
    directions=obj['guard_direction_overrides'];gain=obj['gain'];caps=obj['proposal']
    check(gain['strict_for_primary'] is True and caps['check_fitted_policy_too'] is True and
          caps['kl_direction']=='candidate_to_anchor' and gain['unknown_return_range']==[0,1],
          'unsupported acceptance semantics')
    cap=caps['max_kl_per_input_coarse_events']
    check(all(type(v) in (int,float) and math.isfinite(v) and v>=0 for v in
              (cap,gain['min_lower_gain'],gain['guard_margin'])),'invalid release thresholds')
    metric_names=[primary,*guards]
    mask=roster.get('metric_conditions')
    if mask is None:
        check(node=='P','conditional guard denominators must be registered before fitting')
        eligible={n:set(expected) for n in metric_names}
    else:
        check(set(mask)==set(metric_names),'wrong metric population')
        eligible={n:{tuple(key) for key in keys} for n,keys in mask.items()}
        check(all(v<=set(expected) and len(v)==len(mask[n]) for n,v in eligible.items()) and
              eligible[primary]==set(expected),'metric population differs from the registered conditions')
        if not all(eligible.values()):
            return dict(status='hold',reason='guard has no registered observations')
    from collections import Counter
    count={n:Counter(rid for rid,_ in keys) for n,keys in eligible.items()}
    values={n:[] for n in metric_names}; divergences=[]
    for r in rows:
        p,q=r['anchor_mass'],r['fitted_mass']; metrics=r['utilities']
        events=r['complete_event_ids']
        key=(r['recording'],r['condition']);state,_=expected[key]
        check(events and len(set(events))==len(events)==len(p)==len(q) and set(metrics)=={n for n in values if key in eligible[n]} and
              state==dict(condition=r['condition'],complete_event_ids=events) and
              r['scope']==node,'incomplete or mismatched conditional event set')
        # First validate the absolute mass and reward domains; no shortlist normalization.
        for n,utility in metrics.items():
            lo,hi=bounds(p,q,utility,utility)
            err=r['gain_error_upper'][n]
            check(math.isfinite(err) and err>=0,'missing numerical gain error bound')
            weight=weights[key[0]]/count[n][key[0]]
            values[n].append(weight*((-hi if directions.get(n)=='lower' else lo)-err))
        u=[*p,1-math.fsum(p)];v=[*q,1-math.fsum(q)]
        err=r['kl_error_upper']
        check(math.isfinite(err) and err>=0,'missing numerical KL error bound')
        divergences.append(math.inf if any(y and not x for x,y in zip(u,v)) else
                           math.fsum(y*(math.log(y)-math.log(x)) for x,y in zip(u,v) if y)+err)
    lower={k:math.fsum(v)/math.fsum(weights[rid] for rid in count[k]) for k,v in values.items()}
    over=max(divergences)>cap
    accepted=not over and lower[primary]>gain['min_lower_gain'] and all(lower[k]>=-gain['guard_margin'] for k in guards)
    return dict(status='accepted' if accepted else 'hold',lower_gain=lower,kl_exceeded=over,
                recordings=len(weights),conditions=len(expected))
