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
               'quiescence': {'queues': {'8200': {'running': 0, 'waiting': 0}}, 'established_connections': []},
               'lease_sha256': digest(lockpath.read_bytes()), 'no_model_calls': True}
    recpath = tmp_path / 'reconciliation.json'
    recpath.write_bytes(canonical(receipt))
    pin = lambda p: {'path': str(p), 'sha256': digest(p.read_bytes())}
    assert inspect_settlement(reconciliation=pin(recpath), lease=pin(lockpath), attempt=attempt,
                              observed=['request']) == lock
    with pytest.raises(ValueError, match='settlement'):
        inspect_settlement(reconciliation=pin(recpath), lease=pin(lockpath), attempt=attempt, observed=[])
