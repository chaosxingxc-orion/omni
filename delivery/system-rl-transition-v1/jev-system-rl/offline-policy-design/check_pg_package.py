"""Exercise the real direct-PG registration and queue using CPU fixtures only."""
import base64
import hashlib
import json
import time
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import torch
from safetensors.torch import save

import compile_fresh_generation as registration
from compile_fresh_generation import plan, register, release_ref
from finite_actor import ActorEvents
from finite_groups import identity
from finite_launch import anchor_admission
from package_flow import Flow, put, read
from package_inputs import pack_states
from package_roles import pinned
from pg_anchor_scores import score_slot
from pg_native_material import Material, VerifiedRoute
from pg_producer import TeacherForcedProducer, UnresolvedTrainRoute, factor_lengths, score_inputs
from stream_cursor import StreamCursor


SCOPES = ('P', 'S1', 'S2', 'D', 'system')


def reject(fn, why):
    try:
        fn()
    except ValueError as exc:
        assert why in str(exc), str(exc)
    else:
        raise AssertionError(why)


def repeated_system_path():
    materializer = Material(prepare=None,positions=None,tokenizer=None,horizons=dict.fromkeys(SCOPES[:-1],8),
                            accepted_stop_ids=[2],eos=2,context_limit=32,feature_bins=128)
    actions=dict(P={'a':3,'b':4},S1={'empty':5},D={'yes':6,'no':7})
    def encode(packet, text):
        node=packet['stage']
        return [actions[node][text],2], dict(prompt_ids=[10+SCOPES.index(node)],positions=[[0,1,2]]*3)
    materializer.action=encode
    def packet(stage, seed):
        return dict(stage=stage,branch=stage,sample_id='shared',wire_sha256=identity([stage,seed]))
    def route(choice, seed, *, conflicting=False):
        parents=tuple(dict(packet=packet(stage,seed),text=text,receipt_identity=identity([stage,seed]),
                           finish_reason='stop',activation={'fixture':True})
                      for stage,text in (('P',choice),('S1','empty')))
        return VerifiedRoute(parents,dict(packet('D',seed),conflicting=conflicting),None,identity(seed))
    def scored(_, packet, texts, *args, **kwargs):
        for text in texts:
            reward=int(text=='yes') ^ int(packet['conflicting'])
            yield dict(text=text,reward=float(reward),terminal='native_d',terminal_joint=reward,
                       terminal_identity=identity([text,packet['wire_sha256']]),
                       proof=dict(answer=identity(text),counts=dict(exact=reward),scorer='fixture'))
    scorer=SimpleNamespace(gold=lambda _: {})
    annotation=dict(sample_id='shared',gold_intent_id='intent')
    a, b, a_repeat = route('a',1), route('b',2), route('a',3)
    with patch('pg_native_material.d_candidate_texts',return_value=['yes','no']), patch(
            'pg_native_material.verify_d',side_effect=scored):
        assert materializer.system([a,a_repeat],annotation,scorer,4)==('unresolved',None)
        status, candidate = materializer.system([a,b,a_repeat],annotation,scorer,4)
        assert status=='admitted' and len(candidate['events'])==4
        reject(lambda:materializer.system([a,b,route('a',4,conflicting=True)],annotation,scorer,4),
               'conflicting terminal outcome')


def material(scope, s, env, upstream, blob, key):
    ids = [11, 20+s]
    pos = [list(range(4))]*3
    x = dict(schema='omni-native-train-candidate-v1', split='TRAIN', scope=scope, recording='shared-recording',
             condition=identity([scope,'fixture']), environment=env, upstream=upstream)
    x['model_input'] = dict(audio=key, audio_blob=blob, prompt_ids=ids, positions={'0':pos,'1':pos})
    x['events'] = [dict(tokens=[31+j,2]) for j in range(2)]
    if scope=='system':
        x['model_input'] = dict(audio=key, audio_blob=blob, factors=[
            dict(prompt_ids=[11,20+min(j,3)],positions=pos) for j in range(5)])
        x['factors'] = [dict(node=node,site=node,prompt=identity([11,20+min(j,3)]),tokens=[31+j,2],
                             parents={'P':[],'S1':[],'S2':[1],'D':[0,1,2]}[node])
                        for j,node in enumerate(('P','S1','S2','D','D'))]
        x['events'] = [dict(factors=[0,1,2,3+j],reward=float(j),terminal='native_d',
                            terminal_identity=identity([scope,j])) for j in range(2)]
        return x
    if scope=='P':
        x['online'] = dict(retrieved_candidates=['yes','no'])
        x['labels'] = dict(gold_intent_id='yes')
        outputs = [dict(selected=['no']),dict(selected=['yes'])]
    elif scope=='S1':
        x['online'] = dict(type_universe=['t'])
        x['labels'] = dict(annotated_types=['t'],present_types=['t'])
        outputs = [dict(present_types=[]),dict(present_types=['t'])]
    elif scope=='S2':
        x['online'] = dict(supplied_types=['t'])
        x['labels'] = dict(value_annotation_mask={'t':True},slots={'t':['yes']})
        outputs = [dict(slots={'t':[None]}),dict(slots={'t':['yes']})]
    else:
        for j,e in enumerate(x['events']):
            e.update(terminal='native_d',terminal_identity=identity([scope,j]),terminal_joint=j)
        return x
    for e,o in zip(x['events'],outputs,strict=True):
        e['output'] = dict(o,terminal='valid_final')
    return x


def run(root):
    repeated_system_path()
    def store(name, value):
        path = root/(name+'.json')
        put(path,value)
        return release_ref(path)

    env, upstream = store('env',{'fixture':True}), store('upstream',{'fixture':True})
    model='fixture-model'; boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    assets=store('assets',{'fixture':True})
    # Plan schema requires the registered verified-serving lane shape. This
    # entire tree is isolated; no endpoint exists and no model is loaded.
    policy=store('policy',dict(role='current',version='anchor',artifact_version='anchor',
                              model=model,thinking=False,asset_manifest_ref=assets))
    endpoint=store('endpoint',dict(schema='continuous-training-endpoints-v1', fixture=False,passed=True,
                                 policy_version='anchor',model=model,thinking=False,asset_manifest_ref=assets,
                                 lanes={'a':None}))
    score_files={k:identity(k) for k in ('pg_anchor_scores.py','reference_batch.py','bounded_actor_step.py')}
    law=dict(schema='omni-hf-anchor-scorer-v1',rank=256,alpha=512,arithmetic='fixture',base={'fixture':True},
             members=score_files,limits={'rows_per_rank':4,'padded_tokens_per_rank':16})
    scorer=store('scorer',law)
    verifier=store('native-verifier',dict(schema='omni-native-verifier-release-v1',environment=env['sha256'],
                                         code={'fixture':True}))
    loss=dict(policy_gradient=1.,anchor_reverse_kl=.1)
    profile=dict(loss_mix=loss,model_inputs=dict(serving_model=model),panel=dict(accepted_stop_ids=[2]),
        tasks=dict(P=dict(reward={'rank':1.},rank_by_position=[1.,.75,.5]),
                   S1=dict(reward={'primary':1.},f_beta=2),S2=dict(reward={'primary':1.},f_beta=1),
                   D=dict(reward={'system_terminal':1.})))
    settings=dict(packaging=dict(recordings_per_node_per_package=dict.fromkeys(SCOPES,1),
                                  distinct_recordings_per_full_package=5,packages_per_policy_release=1),
                  consume=dict(recovery_checkpoint_every_packages=1))
    objective=store('objective',{'fixture':True})
    payload=save(dict(input_features=torch.zeros((1,128,1)),feature_attention_mask=torch.ones((1,1),dtype=torch.long)))
    blob,key=base64.b64encode(payload).decode(),hashlib.sha256(payload).hexdigest()
    sources={}; raw={}
    native_root=root/'native'
    def material_ref(scope, value):
        path=native_root/'material'/(identity(value)+'.json')
        put(path,value)
        return release_ref(path)
    for i,scope in enumerate(SCOPES):
        x=material(scope,i,env['sha256'],upstream['sha256'],blob,key)
        proof=dict(schema='omni-native-candidate-verification-v1',
            verified=True,environment=env['sha256'],upstream=upstream['sha256'],verifier=verifier['sha256'],
            content=identity(x))
        proof_path=native_root/'proof'/(identity(proof)+'.json')
        put(proof_path,proof)
        x['native_verification_ref']=release_ref(proof_path)
        raw[scope]=x
        index=store('index-'+scope,dict(schema='omni-native-train-candidate-index-v1',split='TRAIN',scope=scope,
            recording=x['recording'],source_reference='official-'+x['recording'],
            environment=env['sha256'],upstream=upstream['sha256'],disposition='admitted',
            states=[dict(condition=x['condition'],material_ref=material_ref(scope,x),
                         factor_lengths=factor_lengths(dict(x,node=scope)))]))
        shard=store('shard-'+scope,dict(schema='omni-task-train-shard-v1',scope=scope,version='fixture',split='TRAIN',
            rows=[dict(split='TRAIN',scope=scope,recording=x['recording'],input_ref=index)]))
        sources[scope]=store('source-'+scope,dict(schema='omni-task-train-source-v1',scope=scope,version='fixture',split='TRAIN',
                                                recordings=1,shards=[dict(ref=shard,count=1)]))
    reg,hot,score_root,archive,consumer=[root/name for name in ('reg','hot','scores','archive','consumer')]
    for p in (reg,hot,score_root,archive,consumer):
        p.mkdir()
    c=dict(schema='finite-capture-plan-v1',supply='teacher_forced',output_root=str(reg),budget_bytes=0,
           run='fixture',stream='test', nodes=list(SCOPES), policy_ref=policy,environment_ref=env,upstream_ref=upstream,
           profile_ref=store('profile',profile),objective_ref=objective,settings_ref=store('settings',settings),
           anchor_scorer_ref=scorer,native_verifier_ref=verifier,completion_tokens_by_node=dict.fromkeys(SCOPES[:-1],2),
           actor_geometry=dict(world=2,micro=4,accumulation=2,padded_tokens_per_rank=16),tail=False,validator='fixture',publisher='fixture',fence='f0',
           task_train=dict(sources=sources,scan_limit_per_scope=1),
           capture_sessions={'fixture':dict(endpoint_ref=endpoint,run_id='fixture-session',boot_id=boot,lanes=['a'])})
    xp=dict(schema='finite-experiment-v1',training_image='sha256:'+'0'*64,producer_plan=c,
            capture_placement=dict(producer_boot=boot,registration_root=str(reg),run=c['run'],stream=c['stream']),
            roles={'producer':{},'archive':{}},consumer={'deployment':{}})
    g,bindings,reservations=plan(c)
    fixed = dict(packaging={k:v for k,v in settings['packaging'].items()
                            if k!='distinct_recordings_per_full_package'},
                 consume=dict(settings['consume'],recording_micro_batch_size=5))
    reject(lambda:plan(dict(c, settings_ref=store('fixed-settings',fixed),
                            actor_geometry=dict(c['actor_geometry'],world=1,accumulation=4))),
           'duplicate_recording')
    p_only = dict(packaging=dict(fixed['packaging'],recordings_per_node_per_package={'P':1}),
                  consume=dict(fixed['consume'],recording_micro_batch_size=1))
    fg, _, _ = plan(dict(c, nodes=['P'], settings_ref=store('fixed-p-settings',p_only),
                         actor_geometry=dict(c['actor_geometry'],world=1)))
    assert StreamCursor(Flow(fg),p_only,tail=False).recordings_per_step==1
    reject(lambda:plan(dict(c,actor_geometry=dict(world=2,micro=4,accumulation=1))),
           'finite PG factors exceed configured optimizer package capacity')
    more_packages = dict(settings, packaging=dict(settings['packaging'], packages_per_policy_release=2))
    reject(lambda:plan(dict(c,settings_ref=store('insufficient-settings',more_packages))),
           'TRAIN package 2/2 incomplete: D 0/1 (source exhausted')
    f=Flow(g)
    stage=dict(boot_id=boot,initial_actor={'base':law['base']},actor_batch={'arithmetic':law['arithmetic']},
        training={'lora_rank':law['rank'],'lora_alpha':law['alpha']},files=score_files,
        finite_stream=dict(anchor_score_only=dict(material_root=str(native_root),
                          documents=dict(scorer=scorer,bindings=store('bindings',bindings)))))
    allowed=lambda cfg:anchor_admission(cfg,root/'score-worker',f,pinned,root/'actor')
    assert allowed(stage)==native_root
    reject(lambda:allowed(dict(stage,restore_checkpoint={})), 'unqualified anchor')
    reject(lambda:allowed(dict(stage,files=dict(score_files,**{'reference_batch.py':identity('different')}))),
           'unregistered anchor scoring law')
    provenance={'fixture':True}
    reject(lambda:register(dict(xp,training_image='mutable:latest'),provenance),
           'pinned experiment training image')
    assert not (reg/'REGISTERED.json').exists()
    producer=dict(poll_seconds=.001,idle_seconds=1,deadline_epoch=time.time()+5)
    with patch.object(registration,'plan',side_effect=[UnresolvedTrainRoute('waiting S2'),(g,bindings,reservations)]) as wait:
        assert registration.resolve_pg_plan(c,xp['capture_placement'],producer,True)==(g,bindings,reservations)
        assert wait.call_count==2
    with patch.object(registration,'plan',side_effect=ValueError('invalid policy')) as invalid:
        reject(lambda:registration.resolve_pg_plan(c,xp['capture_placement'],producer,True),'invalid policy')
        assert invalid.call_count==1

    # Interrupt after the first projection. On restart the original chosen
    # witnesses must survive even if more ancestor replies are now available.
    def interrupted(path, value, **kwargs):
        if path.name=='TRAIN-RESERVATIONS.json':
            raise OSError('injected registration interruption')
        return put(path, value, **kwargs)
    with patch.object(registration,'put',side_effect=interrupted):
        try:
            register(xp,provenance)
        except OSError as exc:
            assert 'injected registration interruption' in str(exc)
        else:
            raise AssertionError('registration completed despite interrupted projection')
    pending=reg/'TRAIN-REGISTRATION-PENDING.json'
    assert pending.is_file() and not (reg/'REGISTERED.json').exists()
    with patch.object(registration,'plan',side_effect=AssertionError('original TRAIN selection replanned')):
        assert register(xp,provenance)==f.key
    assert not pending.exists()
    assert register(xp,provenance)==register(xp,provenance)==f.key
    assert read(reg/'GENERATION.json')==g and read(reg/'SOURCE-BINDINGS.json')==bindings
    reject(lambda:register(dict(xp,producer_plan=dict(c,publisher='other')),provenance), 'cannot replace original')
    owner=TeacherForcedProducer(f,bindings,profile,pinned(objective),score_root,pinned)
    assert owner.seal_if_ready(hot,0) is None
    assert f.next_package(archive,consumer,0) is None
    tables=[]
    for member in f.slot(0):
        gid,node=member['group'],member['node']
        x=raw[node]; state=dict(x,node=node)
        keys=score_inputs(state)
        table=dict(schema='omni-anchor-forced-scores-v1',anchor=f.g['anchor'],source=scorer['sha256'],
                   condition=x['condition'],material=bindings[gid]['material_ref']['sha256'],inputs=keys,
                   logprob=[[-1.5,-.5] for _ in keys])
        tables.append((score_root/f.key/(gid+'.json'),table))
    for p,t in tables[:-1]:
        put(p,t)
    assert owner.seal_if_ready(hot,0) is None
    p,t=tables[-1]
    put(p,dict(t,anchor=identity('old')))
    reject(lambda:owner.seal_if_ready(hot,0),'registered anchor')
    reject(lambda:score_slot(f,bindings,0,score_root,pinned,lambda *_:None,
           anchor=f.g['anchor'],source=scorer['sha256']), 'registered anchor')
    p.unlink()
    def fixture_forward(lengths,make_input):
        selected={}
        for key,(pr,n) in lengths.items():
            batch=make_input(key)
            assert batch['position_ids'].shape==(1,3,pr+n) and n==2
            assert batch['multi_modal_inputs'][0]['input_features'].shape==(1,128,1)
            selected[key]=[-1.5,-.5]
        assert len(selected)==5
        return selected,dict(fixture=True)
    reject(lambda:score_slot(f,bindings,0,score_root,pinned,lambda *_:({},{}),
           anchor=f.g['anchor'],source=scorer['sha256']), 'incomplete or foreign batch')
    assert not p.exists() and owner.seal_if_ready(hot,0) is None
    assert score_slot(f,bindings,0,score_root,pinned,fixture_forward,anchor=f.g['anchor'],
                      source=scorer['sha256'])==dict(states_scored=1,states_reused=4,unique_rows=5,batch={'fixture':True})
    assert read(p)==t and score_slot(f,bindings,0,score_root,pinned,lambda *_:None,
            anchor=f.g['anchor'],source=scorer['sha256'])['states_reused']==len(SCOPES)
    from io import BytesIO
    import pg_anchor_handoff as handoff
    peer_boot='scoring-peer'
    peer=root/'score-peer'
    spool=root/'score-spool'
    src=dict(xp,anchor_handoff=dict(registration_mirror=str(root/'score-registration'),
             material_source_root=str(native_root),max_transfer_bytes=4<<20),
             anchor_scorer=dict(deployment=dict(boot_id=peer_boot,bundle=str(peer)),
                    anchor_score_only=dict(material_root=str(root/'score-material'))),
             roles=dict(producer=dict(boot_id=boot,teacher_forced_score_root=str(spool))))
    wire=BytesIO()
    def endpoint(buffer, host, fn, sending, *args):
        with patch.object(handoff,'boot',return_value=host):
            wire=handoff.Wire(buffer,4<<20)
            return (fn(src,provenance,wire,*args,sending) if args else fn(src,provenance,wire,sending))
    endpoint(wire,boot,handoff.transfer_material,True)
    material_wire=wire.getvalue()
    reject(lambda:endpoint(BytesIO(material_wire[:-1]),peer_boot,handoff.transfer_material,False),'incomplete')
    assert not (root/'score-registration/REGISTERED.json').exists()
    endpoint(BytesIO(material_wire),peer_boot,handoff.transfer_material,False)
    endpoint(BytesIO(material_wire),peer_boot,handoff.transfer_material,False)
    handoff.verify_local_material(src['anchor_handoff'],f,bindings)
    assert all((root/'score-material/material'/Path(b['material_ref']['path']).name).is_file()
               for b in bindings.values())
    split=dict(stage,boot_id=peer_boot,finite_stream=dict(anchor_score_only=dict(
        stage['finite_stream']['anchor_score_only'],material_root=str(root/'score-material'),
        material_source_root=str(native_root),scoring_boot=peer_boot)))
    assert allowed(split)==root/'score-material'
    for path,table in tables:
        put(peer/'hot/anchor-scores'/f.key/path.name,table)
    put(peer/'hot/anchor-receipts/000000.json',dict(generation=f.key,anchor=f.g['anchor'],
        source=f.g['anchor_scorer'],ordinal=0,optimizer_updates=0,generated_tokens=0))
    scores=BytesIO()
    endpoint(scores,peer_boot,handoff.transfer_scores,True,0)
    transferred=scores.getvalue()
    # Also exercise export after a zero-score failure under the original
    # scorer claim. No alternate SITE or producer registration is needed.
    from finite_owner import anchor_owner_series
    retry=peer.with_name(peer.name+'-retry')
    retry.mkdir(exist_ok=True)
    (peer/'hot').rename(retry/'hot')
    mode={'anchor_score_only':{},'generation_ref':release_ref(reg/'GENERATION.json')}
    registry=peer.parent/'.finite-owners'/anchor_owner_series(f.g,mode['anchor_score_only'])
    def scorer_claim(bundle, **extra):
        put(bundle/'GENERATION.json',f.g)
        put(bundle/'TRAIN.local.json',dict(finite_stream=mode,**extra))
        config=release_ref(bundle/'TRAIN.local.json')['sha256']
        entry=dict(owner=str(bundle),config=config,generation=mode['generation_ref']['sha256'])
        put(registry/(config+'.json'),entry)
        return entry
    first=scorer_claim(peer)
    put(registry/'FIRST.json',first)
    edge=registry/('after-'+first['config']+'.json')
    put(edge,scorer_claim(retry,retry_anchor_owner=str(peer)))
    new=BytesIO()
    endpoint(new,peer_boot,handoff.transfer_scores,True,0)
    assert new.getvalue()==transferred
    # An attempt from another register cannot become the scorer by changing a path.
    invalid=read(edge)
    edge.unlink()
    put(edge,dict(invalid,owner=str(peer)))
    reject(lambda:endpoint(BytesIO(),peer_boot,handoff.transfer_scores,True,0),'different registration')
    edge.unlink()
    put(edge,invalid)
    reject(lambda:endpoint(BytesIO(transferred),peer_boot,handoff.transfer_scores,False,0),'wrong score handoff host')
    reject(lambda:endpoint(BytesIO(transferred[:-1]),boot,handoff.transfer_scores,False,0),'incomplete')
    peer_owner=TeacherForcedProducer(f,bindings,profile,pinned(objective),spool,pinned,scoring_boot=peer_boot)
    assert peer_owner.seal_if_ready(root/'peer-hot',0) is None
    endpoint(BytesIO(transferred),boot,handoff.transfer_scores,False,0)
    endpoint(BytesIO(transferred),boot,handoff.transfer_scores,False,0)
    assert peer_owner.seal_if_ready(root/'peer-hot',0)
    # Change only the verifier's returned evidence; nothing is published.
    def wrong_proof(ref):
        value=pinned(ref)
        if value.get('schema')=='omni-native-candidate-verification-v1':
            return dict(value, content=identity('unrelated'))
        return value
    foreign=TeacherForcedProducer(f,bindings,profile,pinned(objective),score_root,wrong_proof)
    reject(lambda:foreign.seal_if_ready(hot,0),'does not cover')
    assert not f.index(hot,'sealed',0).exists()
    m=owner.seal_if_ready(hot,0)
    assert owner.seal_if_ready(hot,0)==m
    f.archive(archive,0,m,lambda:(hot/'payload'/m['content']).open('rb'),admit_writer=lambda:None)
    ready,file=f.next_package(archive,consumer,0)
    states=[json.loads(row) for row in file.read_bytes().splitlines()]
    assert ready==m and {s['node'] for s in states}==set(SCOPES)
    assert sum('audio_blob' in s['model_input'] for s in states)==1
    fields=pack_states(states,pad=0,context_limit=16)
    assert not torch.count_nonzero(fields['tensors']['old_log_probs'])
    actor=ActorEvents(states,fields,loss,node_weights=dict.fromkeys(SCOPES,1.),loss_compute_backend='cpu_fp64')
    assert actor.denominator==1 and actor.recordings_by_task==dict.fromkeys(SCOPES,1)
    layout=actor.layout(fields,world=2,micro=8,accumulation=1)
    logp=torch.tensor([[-1.1,-.5],[-2.2,-.5]]*6+[[-1.6,-.5]],requires_grad=True,dtype=torch.float64)
    loss_value=logp.new_zeros(())
    for wave in layout['schedules']:
        idx=[x['row'] for x in wave]
        loss_value=loss_value+actor.wave_loss(logp[idx],fields['tensors']['response_mask'][idx],wave)
    gradient,=torch.autograd.grad(loss_value,logp)
    assert torch.isfinite(loss_value) and torch.isfinite(gradient).all() and (gradient!=0).any(dim=1).all()
    cursor=StreamCursor(f,settings,tail=False)
    cursor.advance(m,False)
    cursor.verify_prefix(archive)
    assert cursor.state['successful_optimizer_steps']==0
    return dict(scopes=list(SCOPES),verified_packages=1,action_rows=sum(map(len,actor.groups)),
                physical_recordings=1,model_calls=0,fixture_scores=True,fixture_loss=loss_value.item(),
                split_anchor_handoff=True)


if __name__=='__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--scratch', type=Path, default=Path('/var/tmp'))
    with TemporaryDirectory(dir=parser.parse_args().scratch) as temp:
        print(json.dumps(run(Path(temp)),allow_nan=False))
