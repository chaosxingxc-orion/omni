"""Offline protocol cases. Fixtures exercise the decision, not model or archive acceptance."""
import copy
import json
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace
from finite_decision import decide,judge_node
from finite_groups import identity
from package_roles import archive_headroom
from native_package_stream import validate_packet_session


def run():
    docs={}
    def persist(doc):
        k=identity(doc);docs[k]=copy.deepcopy(doc)
        return dict(path=k,sha256=k,bytes=len(json.dumps(doc)))
    def read(ref): return copy.deepcopy(docs[ref['sha256']])
    here=Path(__file__).parent
    obj=json.loads((here/'objective.example.json').read_bytes())
    profile=json.loads((here/'reward_profile.json').read_bytes())
    g=dict(purpose='fresh_generation',run='fixture',slots=[[dict(recording='fit')]],anchor='old',
           contract=identity([obj,profile]),environment_digest='env',upstream_vector_digest='parents')
    c=dict(purpose=g['purpose'],objective=g['contract'],generation=identity(g),anchor='old',phase=dict(nodes=['P']))
    clock=dict(through=0,generation=identity(g),successful_optimizer_steps=1)
    cp=persist(dict(kind='lora_training_state',recoverable=True,clock=clock,contract=c,step=1))
    pub=dict(checkpoint_ref=cp,scientific_contract=c,step=1,clock=clock,artifact_version='candidate',assets=[dict(sha256='weights')])
    manifest=persist({'commit':cp});arch=dict(intent=dict(run_id='fixture',full_checkpoint=True,source_boot='a'),
        client_boot='b',source_authority_preserved=True,independent_file_and_parent_fsync=True,manifest_sha256=manifest['sha256'])
    state=dict(condition='same',complete_event_ids=['gold','miss'])
    roster=persist(dict(split='TRAIN',scope=['P'],weights={'held':1.},states={'held':state}))
    util={'gold_rank_utility':[1.,0.],'top3_coverage':[1.,0.]}
    row=dict(**state,scope='P',conditions=1,recording='held',anchor_mass=[.5,.5],fitted_mass=[.55,.45],
             utilities=util,gain_error_upper=dict.fromkeys(util,0.),kl_error_upper=0.)
    scores=dict(schema='fitted-policy-boundary-v1',source='measured_fitted_weights',candidate_weights_sha256='weights',
                roster_sha256=roster['sha256'],environment_digest='env',upstream_vector_digest='parents',anchor='old',
                candidate='candidate',checkpoint_sha256=cp['sha256'],rows=[row])
    evidence=dict(generation_ref=persist(g),objective_ref=persist(obj),profile_ref=persist(profile),archive_complete_ref=persist(arch),
                  archived_manifest_ref=manifest,acceptance_roster_ref=roster)
    def evalrow(r):
        return decide(pub,dict(evidence,fitted_scores_ref=persist(dict(scores,rows=[r]))),read)['status']
    assert evalrow(row)=='accepted'
    assert evalrow(dict(row,fitted_mass=[.9,.1]))=='hold'
    assert evalrow(dict(row,fitted_mass=[.5,.5]))=='hold'
    assert evalrow(dict(row,utilities={**util,'top3_coverage':[0,1]}))=='hold'
    assert evalrow(dict(row,anchor_mass=[.3,.2],fitted_mass=[.35,.15]))=='hold'
    def reject(fn):
        try:fn()
        except ValueError:return
        raise AssertionError('foreign or incomplete evidence accepted')
    reject(lambda:evalrow(dict(row,recording='fit')))
    reject(lambda:evalrow(dict(row,complete_event_ids=['other','miss'])))
    reject(lambda:evalrow(dict(row,fitted_mass=[.8,.3])))
    reject(lambda:decide(pub,dict(evidence,archive_complete_ref=persist(dict(arch,client_boot='a')),
           fitted_scores_ref=persist(scores)),read))
    reject(lambda:decide(dict(pub,scientific_contract=dict(c,purpose='historical_offline_diagnostic')),evidence,read))
    reject(lambda:validate_packet_session(dict(run_id='new',boot_id='same'),dict(run_id='old',boot_id='same')))
    # S1 has disjoint positive/empty guard denominators, even within one recording.
    sk=['fold_type_fbeta','annotated_type_recall','empty_fold_false_positive_rate']
    conds=[dict(state,condition=k) for k in ('positive','empty')]
    masks={n:[['held',s['condition']] for s in selected] for n,selected in zip(sk,[conds,conds[:1],conds[1:]])}
    population=dict(states={'held':conds},weights={'held':1.},metric_conditions=masks)
    mixed=[]
    for s in conds:
        positive=s['condition']=='positive'
        u={sk[0]:[1.,0.],sk[1] if positive else sk[2]:[1.,0.] if positive else [0.,1.]}
        mixed.append(dict(row,**s,scope='S1',utilities=u,gain_error_upper=dict.fromkeys(u,0.)))
    assert judge_node(obj,'S1',population,mixed,set())['status']=='accepted'
    assert judge_node(obj,'S1',dict(population,metric_conditions=dict(masks,empty_fold_false_positive_rate=[])),
                      mixed,set())['status']=='hold'
    for free,available in [(8_000,-1),(18_000,-1),(8_000,30_000)]:
        st=SimpleNamespace(f_blocks=100_000,f_bavail=free,f_frsize=1<<30,f_files=100_000,f_favail=available)
        with patch('os.statvfs',return_value=st):reject(lambda:archive_headroom(Path('.'),0))
    absolute=100_000_000_000
    for free,inodes,accept in [(absolute+1,50,True),(absolute,50,False),(absolute+1,-1,False),(absolute+1,49,False)]:
        st=SimpleNamespace(f_blocks=10**13,f_bavail=free,f_frsize=1,f_files=1000,f_favail=inodes)
        with patch('os.statvfs',return_value=st):
            probe=lambda:archive_headroom(Path('.'),1,min_free_bytes=absolute)
            probe() if accept else reject(probe)
    return dict(scope='CPU fixture',accepted=2,held=5,rejected_evidence=6,rejected_storage=6)


if __name__=='__main__': print(json.dumps(run(),sort_keys=True))
