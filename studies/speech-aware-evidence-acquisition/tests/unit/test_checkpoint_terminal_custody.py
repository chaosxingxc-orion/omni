import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'scripts' / 'environment'))
from checkpoint_terminal_custody import inspect_generation, validate_terminal_custody
from speech_aware_evidence_acquisition.core.contact_journal import ContactJournal, canonical, digest
from test_frozen_core_adapter import _plan, _payload


def test_generation_observed_and_terminal(tmp_path):
    plan = _plan()
    journal = ContactJournal(tmp_path, plan, 'bare-core')
    payload = _payload(request_id='req-1', history=[{'role': 'control', 'contact_id': 'solver:1'}])
    journal.intent(payload)
    journal.response('req-1', digest(canonical(payload)), b'{}', 0.1)
    path = tmp_path / 'attempts' / plan.run_id / (plan.attempt_id + '.json')
    path.parent.mkdir(parents=True)
    attempt = {'schema': 'saea-attempt-v1', 'state': 'ABORTED', 'run_id': plan.run_id,
               'attempt_id': plan.attempt_id, 'carrier_lock_key': plan.carrier_lock_key,
               'actual': {'calls': 1, 'audio_seconds': payload['audio_seconds']}}
    path.write_bytes(canonical(attempt))
    assert inspect_generation(data_root=tmp_path, plan=plan, arm='bare-core')['observed_requests'] == ['req-1']
    attempt['state'] = 'OPENED'
    path.write_bytes(canonical(attempt))
    with pytest.raises(ValueError, match='ABORTED'):
        inspect_generation(data_root=tmp_path, plan=plan, arm='bare-core')
    attempt['state'] = 'ABORTED'
    path.write_bytes(canonical(attempt))
    journal._path('req-1', 'response').unlink()
    with pytest.raises(ValueError, match='unknown'):
        inspect_generation(data_root=tmp_path, plan=plan, arm='bare-core')


def test_fit_join_and_missing_custody(tmp_path):
    from dataclasses import asdict, replace
    from checkpoint_terminal_custody import inspect_fit
    from speech_aware_evidence_acquisition.core.contact_journal import logical_contact
    from speech_aware_evidence_acquisition.core.native_fit_recovery import NativeFitJournal
    from speech_aware_evidence_acquisition.core.preparation import _artifact_bytes, digest as object_digest
    from speech_aware_evidence_acquisition.core.preparation_fit import boundary_identity

    plan = _plan()
    fit_plan = replace(plan, run_id='SAEA-FIT-UNIT-TEST', attempt_id='fit-v1', planned_model_calls=3)
    journal = ContactJournal(tmp_path, plan, 'raw-speech-agent-native-tools')
    payload = _payload(request_id='req-fit', history=[{'role': 'control', 'contact_id': 'solver:1'}])
    payload['raw_speech_query'] = {'media_relpath': 'audio.wav', 'sha256': 'a' * 64}
    identity = logical_contact(payload)
    key = object_digest(identity)
    session = {'model': 'fixture'}
    boundary = boundary_identity((payload,))
    inputs = {'config_sha256': 'b' * 64, 'sources': {'boundary_sha256': boundary, 'required_identity': session}}
    native = {**identity, 'contact_identity_sha256': key, 'capacity_scope': 'actual-variable-trajectory-contact',
              'raw_speech_query': payload['raw_speech_query']}
    artifact_inputs = {**inputs, 'native_contact': native, 'fit_plan': asdict(fit_plan)}
    output = {**identity, 'contact_identity_sha256': key, 'boundary_sha256': boundary,
              'every_request_fits': True, 'rows': [{'measured_prompt_tokens': 42}], 'session_id': 'session',
              'session_identity_sha256': object_digest(session), 'contacts': 1,
              'contact_counts': {'POST /tokenize': 1}, 'cumulative_contacts': 1}
    root = tmp_path / 'prepared' / fit_plan.run_id / fit_plan.attempt_id
    root.mkdir(parents=True)
    artifact = root / (key + '.request-fit.json')
    artifact.write_bytes(_artifact_bytes(kind='request-fit', inputs=artifact_inputs, output=output, contact_class='tokenizer'))
    endpoint = Path(str(artifact) + '.contacts.jsonl')
    endpoint.write_bytes(canonical({**identity, 'contact_identity_sha256': key, 'contact': 1,
        'method': 'POST', 'route': '/tokenize', 'run_id': fit_plan.run_id, 'attempt_id': fit_plan.attempt_id,
        'generation_run_id': plan.run_id, 'session_id': 'session'}) + b'\n')
    kwargs = dict(journal=journal, prepared_root=root, logical_prepared_root=root, fit_plan=fit_plan,
                  session_identity=session, max_contacts=3, roster=[identity['sample_id']])
    assert inspect_fit(**kwargs)['missing_custody'] == 1
    receipt = {**identity, 'contact_identity_sha256': key, 'contact_class': 'tokenizer',
               'path': str(artifact), 'sha256': digest(artifact.read_bytes())}
    NativeFitJournal(tmp_path, plan, journal.identity['arm']).record(payload, inputs, receipt, 42, session)
    result = inspect_fit(**kwargs)
    assert result['endpoint_calls'] == 1 and result['missing_custody'] == 0
    artifact.unlink()
    with pytest.raises(ValueError, match='unknown'):
        inspect_fit(**kwargs)


def test_checkpoint_header_and_digest(tmp_path):
    from checkpoint_terminal_custody import inspect_checkpoint
    from speech_aware_evidence_acquisition.core.row_checkpoint import RowCheckpointWriter
    plan = _plan()
    writer = RowCheckpointWriter(tmp_path, plan.run_id, plan.attempt_id,
        identity={'protocol_hash': plan.protocol_hash, 'split_identity_hash': plan.split_identity_hash})
    writer.close()
    checkpoint_hash = digest(writer.path.read_bytes())
    assert inspect_checkpoint(path=writer.path, sha256=checkpoint_hash, plan=plan).header['run_id'] == plan.run_id
    with pytest.raises(ValueError, match='header'):
        inspect_checkpoint(path=writer.path, sha256=checkpoint_hash, plan=_plan(protocol_hash='c' * 64))
    with pytest.raises(Exception, match='hashes'):
        inspect_checkpoint(path=writer.path, sha256='0' * 64, plan=plan)


def test_inventory_detects_new_file_and_byte_changes(tmp_path):
    from checkpoint_terminal_custody import inventory_snapshot
    path = tmp_path / 'one'
    path.write_bytes(b'original')
    inventory = [{'root': str(tmp_path), 'files': {'one': digest(b'original')}}]
    assert inventory_snapshot(inventory)
    path.write_bytes(b'changed')
    with pytest.raises(ValueError, match='inventory'):
        inventory_snapshot(inventory)
    path.write_bytes(b'original')
    (tmp_path / 'orphan').write_bytes(b'extra')
    with pytest.raises(ValueError, match='inventory'):
        inventory_snapshot(inventory)


def test_native_settlement_pins_and_observed_set(tmp_path):
    from checkpoint_terminal_custody import inspect_settlement
    attempt = {'state': 'ABORTED', 'run_id': 'run', 'attempt_id': 'old'}
    lock = {'run_id': 'run', 'attempt_id': 'old', 'pid': 10, 'session_id': 'session'}
    lockpath = tmp_path / 'preserved-flight.lock.json'
    lockpath.write_bytes(canonical(lock))
    receipt = {'container': 'container-id', 'state': {'Running': False, 'Status': 'exited', 'Pid': 0},
               'attempt': attempt, 'observed_requests': ['request'],
               'quiescence': {'queues': {'8200': {'vllm:num_requests_running': 0, 'vllm:num_requests_waiting': 0}}, 'established_connections': [], 'time': 1.0},
               'lease_sha256': digest(lockpath.read_bytes()), 'no_model_calls': True}
    recpath = tmp_path / 'reconciliation.json'
    recpath.write_bytes(canonical(receipt))
    pin = lambda p: {'path': str(p), 'sha256': digest(p.read_bytes())}
    assert inspect_settlement(reconciliation=pin(recpath), lease=pin(lockpath), attempt=attempt,
                              observed=['request']) == lock
    with pytest.raises(ValueError, match='settlement'):
        inspect_settlement(reconciliation=pin(recpath), lease=pin(lockpath), attempt=attempt, observed=[])


def test_full_terminal_fixture(tmp_path):
    import subprocess
    from dataclasses import asdict, replace
    from _vllm_world import VllmWorld, PROTOCOL_ARGS
    from speech_aware_evidence_acquisition.core.config import _compose_fragments, protocol_hash
    from speech_aware_evidence_acquisition.core.flight.checkpoint_compatibility import IMPLEMENTATION, STUDY_PREFIX
    from speech_aware_evidence_acquisition.core.native_fit_recovery import NativeFitJournal
    from speech_aware_evidence_acquisition.core.preparation import _artifact_bytes, artifact_inputs, digest as object_digest
    from speech_aware_evidence_acquisition.core.preparation_fit import boundary_identity
    from speech_aware_evidence_acquisition.core.row_checkpoint import RowCheckpointWriter
    from speech_aware_evidence_acquisition.core.session.vllm_resident import required_identity
    from speech_aware_evidence_acquisition.data.splits import prefixed, split_identity_hash

    source = Path(__file__).resolve().parents[2]
    world = VllmWorld(tmp_path / 'world')
    repo = tmp_path / 'git'; repo.mkdir()
    study = repo / STUDY_PREFIX
    data = tmp_path / 'data'; data.mkdir()
    sample = '5000001'; arm = 'raw-speech-agent-native-tools'
    split = split_identity_hash(prefixed('earnings22-original', [sample]))
    names = {'model':'m','dataset':'d','baseline':'b','experiment':'e'}
    model = {'transport':'vllm', 'server_args':PROTOCOL_ARGS, 'model_materialization_root':str(world.materialization_root),
             'runtime_receipt':'receipts/runtime-vllm.json'}
    base = {'arm':arm, 'policy':'phase-native-intent-slot-batched-v1',
            'native_contact_fit':{'run_id':'SAEA-FIT-UNIT-TEST','attempt_id':'fit-v1','contact_cap':3}}
    source_plan = _plan(split_identity_hash=split)
    exp = {'cells':[{'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id}]}
    docs = {'model':model,'dataset':{'fixture_dataset':'test'},'baseline':base,'experiment':exp}
    def put(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(canonical(value) if not isinstance(value, bytes) else value)
    for kind in names:
        put(study/'configs'/kind/(names[kind]+'.json'), docs[kind])
    policy = 'phase-native-intent-slot-batched-v1'
    put(study/'configs/policy'/(policy+'.json'), (source/'configs/policy'/(policy+'.json')).read_bytes())
    implementation = {'runtime':'core/flight/runtime.py','transport':'core/model/transport.py',
        'preparation_fit':'core/preparation_fit.py','preparation':'core/preparation.py','config':'core/config.py',
        'runtime_view':'rails/adapters/runtime_view.py','core_client':'rails/core_client.py',
        'speech_features':'core/model/speech_features.py'}
    for rel in implementation.values():
        p = 'src/speech_aware_evidence_acquisition/' + rel
        put(study/p, (source/p).read_bytes())
    for rel in IMPLEMENTATION.values():
        if not (study/rel).exists(): put(study/rel, (source/rel).read_bytes())
    receipt_path = study/'docs/receipts/runtime-vllm.json'
    put(receipt_path, world.receipt())
    for args in (['init','-q'], ['add','.'], ['-c','user.name=Test','-c','user.email=test@localhost','commit','-qm','fixture']):
        subprocess.run(['git',*args],cwd=repo,check=True,capture_output=True)
    def git(*args): return subprocess.check_output(['git',*args],cwd=repo)
    commit = git('rev-parse','HEAD').decode().strip()
    obj = tmp_path/'commit'; obj.write_bytes(git('cat-file','commit',commit))
    listing = tmp_path/'listing'; listing.write_bytes(git('ls-tree','-r','--full-tree',commit))
    archive = tmp_path/'archive.tar'; archive.write_bytes(git('archive',commit))
    def pin(path): return {'path':str(path), 'sha256':digest(path.read_bytes())}
    from speech_aware_evidence_acquisition.core.data_root_placeholder import collapse_data_root
    normalized = {k: collapse_data_root(v, str(world.materialization_root)) for k,v in docs.items()}
    composed = _compose_fragments(names, normalized, str(world.materialization_root))
    source_plan = replace(source_plan, protocol_hash=protocol_hash(composed.config_hash, arm, split))
    header = {'config_hash':composed.config_hash,'protocol_hash':source_plan.protocol_hash,'split_identity_hash':split,
              'implementation':{k:digest((study/p).read_bytes()) for k,p in IMPLEMENTATION.items()}}
    writer = RowCheckpointWriter(data/'runs'/source_plan.run_id/source_plan.attempt_id,source_plan.run_id,source_plan.attempt_id,identity=header)
    writer.close(); checkpoint = writer.path
    journal = ContactJournal(data,source_plan,arm)
    payload = _payload(request_id='request',history=[{'role':'control','contact_id':'solver:1'}])
    payload['raw_speech_query'] = {'media_relpath':'audio.wav','sha256':'a'*64}
    journal.intent(payload); journal.response('request',digest(canonical(payload)),b'{}',0.1)
    attempt = {'schema':'saea-attempt-v1','state':'ABORTED','run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id,
               'carrier_lock_key':source_plan.carrier_lock_key,'actual':{'calls':1,'audio_seconds':payload['audio_seconds']}}
    attempt_path = data/'attempts'/source_plan.run_id/(source_plan.attempt_id+'.json'); put(attempt_path,attempt)
    roster_path = tmp_path/'roster.json'
    put(roster_path,{'carrier_lock_key':source_plan.carrier_lock_key,'split_role':source_plan.split_role,
                     'split_identity_hash':split,'items':[{'sample_id':sample}]})
    plan_doc = {'execution_plan':asdict(source_plan),'composed_config_hash':composed.config_hash}
    plan_path = tmp_path/'plan.json'; put(plan_path,plan_doc)
    session = required_identity(fragment=model,model_fragment='m',runtime_receipt=world.receipt(),
                                receipt_path=receipt_path,host='127.0.0.1',port=8200)
    boundary = boundary_identity((payload,))
    impl = {k:digest((study/'src/speech_aware_evidence_acquisition'/v).read_bytes()) for k,v in implementation.items()}
    inputs = artifact_inputs(config=composed.values,split_identity_hash=split,sources={'boundary_sha256':boundary,
                   'required_identity':session,'runtime_receipt':world.receipt(),'implementation':impl})
    key = object_digest({'sample_id':sample,'agent_contact_id':'solver:1'})
    native = {'sample_id':sample,'agent_contact_id':'solver:1','contact_identity_sha256':key,
              'capacity_scope':'actual-variable-trajectory-contact','raw_speech_query':payload['raw_speech_query']}
    fit_plan = replace(source_plan,run_id=base['native_contact_fit']['run_id'],attempt_id='fit-v1',planned_model_calls=3)
    fit_root = data/'prepared'/fit_plan.run_id/fit_plan.attempt_id; fit_root.mkdir(parents=True)
    artifact = fit_root/(key+'.request-fit.json')
    output = {'sample_id':sample,'agent_contact_id':'solver:1','contact_identity_sha256':key,'boundary_sha256':boundary,
              'every_request_fits':True,'rows':[{'measured_prompt_tokens':42}],'session_id':'session',
              'session_identity_sha256':object_digest(session),'contacts':1,'contact_counts':{'POST /tokenize':1},'cumulative_contacts':1}
    artifact.write_bytes(_artifact_bytes(kind='request-fit',inputs={**inputs,'native_contact':native,'fit_plan':asdict(fit_plan)},output=output,contact_class='tokenizer'))
    endpoint = Path(str(artifact)+'.contacts.jsonl')
    put(endpoint,canonical({'sample_id':sample,'agent_contact_id':'solver:1','contact_identity_sha256':key,'contact':1,
            'method':'POST','route':'/tokenize','run_id':fit_plan.run_id,'attempt_id':fit_plan.attempt_id,
            'generation_run_id':source_plan.run_id,'session_id':'session'})+b'\n')
    NativeFitJournal(data,source_plan,arm).record(payload,inputs,{'path':str(artifact),'sha256':digest(artifact.read_bytes()),
        'sample_id':sample,'agent_contact_id':'solver:1','contact_identity_sha256':key,'contact_class':'tokenizer'},42,session)
    custody_path = next(journal.root.glob('*.fit.json'))
    custody_doc = json.loads(custody_path.read_bytes())
    custody_doc['receipt']['path'] = str(world.materialization_root/'prepared'/fit_plan.run_id/fit_plan.attempt_id/artifact.name)
    custody_path.write_bytes(canonical(custody_doc))
    lock_path = tmp_path/'preserved-flight.lock.json'; put(lock_path,{'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id,'pid':10,'session_id':'session'})
    reconciliation = tmp_path/'reconciliation.json'; put(reconciliation,{'container':'id','state':{'Running':False,'Status':'exited','Pid':0},
        'attempt':attempt,'observed_requests':['request'],'quiescence':{'queues':{'8200':{'vllm:num_requests_running':0,'vllm:num_requests_waiting':0}},'established_connections':[], 'time':1.0},
        'lease_sha256':digest(lock_path.read_bytes()),'no_model_calls':True})
    dummy = pin(obj)
    bridge = {'schema':'saea-checkpoint-image-release-v1','predecessor_commit':commit,'predecessor_fragments':names,
       'successor_attempt_id':'next','change':'image-release-operational-v1',
       'evidence':{'commit_object':pin(obj),'tree_listing':pin(listing),'source_archive':pin(archive),
          'release_manifest':dummy,'source_review':dummy,'reference_pins':dummy,'startup_data_root':str(world.materialization_root)}}
    roots = [journal.root, attempt_path.parent, checkpoint.parent, fit_root]
    inventory = [{'root':str(root),'files':{p.relative_to(root).as_posix():digest(p.read_bytes()) for p in root.rglob('*') if p.is_file()}} for root in roots]
    ancestor = {'attempt_id':source_plan.attempt_id,'plan':pin(plan_path),'checkpoint':pin(checkpoint),'generation_root':str(data),
        'prepared_root':str(fit_root),'logical_prepared_root':str(world.materialization_root/'prepared'/fit_plan.run_id/fit_plan.attempt_id),'roster':pin(roster_path),'bridge_key':source_plan.attempt_id,
        'reconciliation':pin(reconciliation),'lease':pin(lock_path)}
    index = tmp_path/'index.json'; put(index,{'schema':'saea-checkpoint-terminal-custody-v1','ancestors':[ancestor],'inventory':inventory})
    cfg = {'repo':str(source),'target':{'attempt_id':'next'},'terminal':{'resume_from':{'attempt_id':source_plan.attempt_id,
           'checkpoint_sha256':digest(checkpoint.read_bytes())},'bridge':bridge,'evidence':[pin(index),pin(plan_path),pin(checkpoint),
           pin(roster_path),pin(reconciliation),pin(lock_path),pin(receipt_path)]}}
    result = validate_terminal_custody(cfg=cfg,candidate={'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id},plan=plan_doc,data=data)
    assert result['generation_calls'] == 1 and result['fit_endpoint_calls'] == 1

    import copy
    wrong = copy.deepcopy(cfg)
    wrong['terminal']['resume_from']['attempt_id'] = 'other'
    with pytest.raises(ValueError):
        validate_terminal_custody(cfg=wrong,candidate={'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id},plan=plan_doc,data=data)
    bad_candidate = {'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id,'protocol_hash':'0'*64}
    with pytest.raises(ValueError, match='candidate'):
        validate_terminal_custody(cfg=cfg,candidate=bad_candidate,plan=plan_doc,data=data)
    extra = fit_root/'orphan.request-fit.json.contacts.jsonl'; extra.write_bytes(b'{}\n')
    with pytest.raises(ValueError, match='inventory'):
        validate_terminal_custody(cfg=cfg,candidate={'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id},plan=plan_doc,data=data)
    extra.unlink()
    journal._path('request','response').unlink()
    with pytest.raises(ValueError, match='inventory'):
        validate_terminal_custody(cfg=cfg,candidate={'run_id':source_plan.run_id,'attempt_id':source_plan.attempt_id},plan=plan_doc,data=data)
