"""Read-only primitives for checkpoint terminal custody.

The complete terminal evidence contract is not yet implemented.  In particular,
individual successful checks below must never be used to authorize a successor.
"""
from __future__ import annotations

import json
import math
import os
from pathlib import Path

from speech_aware_evidence_acquisition.core.attempts import AttemptStore
from speech_aware_evidence_acquisition.core.contact_journal import ContactJournal
from speech_aware_evidence_acquisition.core.row_checkpoint import read_checkpoint


def inspect_generation(*, data_root, plan, arm, source_root=None):
    """Verify a single ABORTED attempt and its complete generation journal.

    This is only one part of the terminal audit. FIT, producer quiescence,
    ancestry, checkpoint provenance, and inventory pins are separate duties.
    No record is modified and an unknown response is never retried.
    """
    root = Path(data_root)
    journal = ContactJournal(root, plan, arm, source_root=source_root)
    attempt_path = AttemptStore(root / 'attempts').handle(plan.run_id, plan.attempt_id).path
    attempt = json.loads(attempt_path.read_bytes())
    if (attempt.get('schema') != 'saea-attempt-v1' or attempt.get('state') != 'ABORTED'
            or attempt.get('run_id') != plan.run_id or attempt.get('attempt_id') != plan.attempt_id
            or attempt.get('carrier_lock_key') != plan.carrier_lock_key):
        raise ValueError('attempt is not the registered ABORTED predecessor')
    if os.path.lexists(journal.root / 'retirement.json'):
        raise ValueError('retired predecessor cannot be resumed')
    if journal.root.is_symlink():
        raise ValueError('journal root cannot be a symlink')
    files = list(journal.root.iterdir()) if journal.root.exists() else []
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError('journal contains a non-regular file')
    intents = [p for p in files if p.name.endswith('.intent.json')]
    responses = {p for p in files if p.name.endswith('.response.json')}
    expected = set()
    audio = []
    seen = set()
    for path in intents:
        record = json.loads(path.read_bytes())
        rid = record['request_id']
        if rid in seen or path != journal._path(rid, 'intent'):
            raise ValueError('duplicate or misnamed generation intent')
        seen.add(rid)
        observed = journal.inspect(rid)
        if observed['state'] != 'observed':
            raise ValueError('generation outcome unknown; reconciliation required')
        expected.add(journal._path(rid, 'response'))
        seconds = observed['intent']['payload'].get('audio_seconds')
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError('generation audio usage is invalid')
        audio.append(seconds)
    if responses != expected:
        raise ValueError('orphan generation response')
    actual = attempt.get('actual', {})
    calls, seconds = actual.get('calls'), actual.get('audio_seconds')
    if (type(calls) is not int or calls != len(intents)
            or type(seconds) not in (int, float) or not math.isfinite(seconds)
            or not math.isclose(seconds, math.fsum(audio), rel_tol=1e-12, abs_tol=1e-9)):
        raise ValueError('generation attempt and journal usage differ')
    return {'run_id': plan.run_id, 'attempt_id': plan.attempt_id,
            'observed_requests': sorted(seen), 'actual': actual}


def inspect_checkpoint(*, path, sha256, plan):
    """Read the native hash chain and bind its header to the predecessor plan."""
    document = read_checkpoint(Path(path), expected_sha256=sha256)
    for field in ('run_id', 'attempt_id', 'protocol_hash', 'split_identity_hash'):
        if document.header.get(field) != getattr(plan, field):
            raise ValueError('checkpoint header differs from predecessor ' + field)
    return document



def inspect_fit(*, journal, prepared_root, logical_prepared_root, fit_plan,
                session_identity, max_contacts, roster):
    """Join a raw-speech FIT run in both directions, without contacting it.

    The caller must independently authenticate the plan, roster, limits, session,
    directory inventory, and mapping against the producer's pinned source.
    An artifact without wrapper custody is returned as known but unrecoverable;
    an endpoint without an artifact raises because its HTTP result is unknown.
    """
    from collections import Counter
    from dataclasses import asdict
    from speech_aware_evidence_acquisition.core.contact_journal import (
        canonical, comparable_request, digest, logical_contact)
    from speech_aware_evidence_acquisition.core.preparation import load_artifact, digest as object_digest
    from speech_aware_evidence_acquisition.core.preparation_fit import boundary_identity

    root = Path(prepared_root)
    logical_root = Path(logical_prepared_root)
    if not logical_root.is_absolute() or not root.is_dir() or root.is_symlink():
        raise ValueError('explicit existing FIT mapping required')
    if type(max_contacts) is not int or max_contacts < 1 or not roster or len(set(roster)) != len(roster):
        raise ValueError('unique roster and positive contact limit required')
    fit_plan.validate()
    files = list(root.iterdir())
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError('invalid FIT directory entry')
    artifacts = {p for p in files if p.name.endswith('.request-fit.json')}
    endpoints = {p for p in files if p.name.endswith('.request-fit.json.contacts.jsonl')}
    unknown_files = {p for p in files if p not in artifacts and p not in endpoints
                     and not p.name.endswith('.lock')}
    if unknown_files:
        raise ValueError('unexpected FIT file or start marker')
    if {Path(str(p) + '.contacts.jsonl') for p in artifacts} != endpoints:
        raise ValueError('FIT endpoint without artifact or artifact without endpoint: unknown')
    custodies = list(journal.root.glob('*.fit.json')) if journal.root.exists() else []
    linked = {}
    for path in custodies:
        doc = json.loads(path.read_bytes())
        payload = doc['payload']
        if (path.is_symlink() or doc.get('schema') != 'saea-native-fit-custody-v1'
                or doc.get('identity') != journal.identity
                or path.name != digest(canonical(comparable_request(payload))) + '.fit.json'):
            raise ValueError('FIT custody identity differs')
        receipt = doc['receipt']
        logical_path = Path(receipt['path'])
        if logical_path.parent != logical_root:
            raise ValueError('FIT receipt outside explicit mapped directory')
        artifact = root / logical_path.name
        if artifact in linked or artifact not in artifacts:
            raise ValueError('duplicate or missing FIT artifact')
        linked[artifact] = doc
    sequences, counts, results = [], Counter(), []
    contact_ids = set()
    if fit_plan.planned_model_calls != len(roster) * max_contacts:
        raise ValueError('raw FIT cap differs from roster and program')
    for artifact in sorted(artifacts):
        doc = json.loads(artifact.read_bytes())
        inputs, native = doc['inputs'], doc['inputs']['native_contact']
        output = load_artifact(artifact, expected_sha256=digest(artifact.read_bytes()),
                               kind='request-fit', inputs=inputs)
        if doc['contact_class'] != 'tokenizer' or inputs['fit_plan'] != asdict(fit_plan):
            raise ValueError('FIT artifact class or actual plan differs')
        sample, contact = native['sample_id'], native['agent_contact_id']
        identity = object_digest({'sample_id': sample, 'agent_contact_id': contact})
        if (sample not in roster or native.get('contact_identity_sha256') != identity
                or artifact.name != identity + '.request-fit.json'
                or output.get('sample_id') != sample or output.get('agent_contact_id') != contact
                or output.get('contact_identity_sha256') != identity
                or native.get('capacity_scope') != 'actual-variable-trajectory-contact'):
            raise ValueError('FIT sample/contact identity differs')
        if contact in contact_ids:
            raise ValueError('duplicate FIT contact identity')
        contact_ids.add(contact)
        counts[sample] += 1
        endpoint = Path(str(artifact) + '.contacts.jsonl')
        lines = endpoint.read_bytes().splitlines()
        events = [json.loads(line) for line in lines]
        if len(events) != 1:
            raise ValueError('raw FIT requires exactly one endpoint event')
        for event in events:
            if (event.get('run_id') != fit_plan.run_id or event.get('attempt_id') != fit_plan.attempt_id
                    or event.get('generation_run_id') != journal.identity['run_id']
                    or event.get('sample_id') != sample or event.get('agent_contact_id') != contact
                    or event.get('contact_identity_sha256') != identity
                    or event.get('method') != 'POST' or event.get('route') != '/tokenize'
                    or event.get('session_id') != output.get('session_id')
                    or type(event.get('contact')) is not int or event['contact'] < 1):
                raise ValueError('FIT endpoint identity or route differs')
            sequences.append(event['contact'])
        routes = Counter(e['method'] + ' ' + e['route'] for e in events)
        if (output.get('contacts') != len(events) or output.get('contact_counts') != dict(routes)
                or output.get('cumulative_contacts') != events[-1]['contact']
                or output.get('session_identity_sha256') != object_digest(session_identity)
                or inputs['sources']['required_identity'] != session_identity):
            raise ValueError('FIT endpoint output or session differs')
        if (type(output.get('every_request_fits')) is not bool
                or not isinstance(output.get('rows'), list) or len(output['rows']) != 1
                or type(output['rows'][0].get('measured_prompt_tokens')) is not int
                or output['rows'][0]['measured_prompt_tokens'] < 0):
            raise ValueError('FIT artifact lacks a valid measured result')
        custody = linked.get(artifact)
        status = ('returned_missing_custody' if output['every_request_fits']
                  else 'capacity_rejected_missing_custody')
        if custody is not None:
            payload, receipt = custody['payload'], custody['receipt']
            expected_inputs = {**custody['inputs'], 'native_contact': native, 'fit_plan': asdict(fit_plan)}
            measured = custody['measured_prompt_tokens']
            if (receipt.get('sha256') != digest(artifact.read_bytes())
                    or receipt.get('contact_class') != 'tokenizer'
                    or receipt.get('sample_id') != sample or receipt.get('agent_contact_id') != contact
                    or receipt.get('contact_identity_sha256') != identity
                    or custody.get('endpoint_journal_sha256') != digest(endpoint.read_bytes())
                    or custody.get('session_identity') != session_identity
                    or inputs != expected_inputs or logical_contact(payload) != {'sample_id': sample, 'agent_contact_id': contact}
                    or inputs['sources']['boundary_sha256'] != boundary_identity((payload,))
                    or output.get('boundary_sha256') != boundary_identity((payload,))
                    or native.get('raw_speech_query') != payload.get('raw_speech_query')
                    or output.get('every_request_fits') is not True
                    or type(measured) is not int or measured < 0
                    or len(output['rows']) != 1 or output['rows'][0].get('measured_prompt_tokens') != measured):
                raise ValueError('FIT custody, input, boundary or output differs')
            status = 'success_recoverable'
        results.append({'sample_id': sample, 'agent_contact_id': contact, 'status': status,
                        'artifact_sha256': digest(artifact.read_bytes()), 'endpoint_contacts': len(events)})
    if any(n > max_contacts for n in counts.values()):
        raise ValueError('FIT sample contact limit exceeded')
    if sorted(sequences) != list(range(1, len(sequences) + 1)) or len(sequences) > fit_plan.planned_model_calls:
        raise ValueError('FIT sequence gap, duplicate or budget exceeded')
    return {'endpoint_calls': len(sequences), 'contacts': results,
            'missing_custody': sum(x['status'] != 'success_recoverable' for x in results)}


def validate_terminal_custody(*, cfg, candidate, plan, data):
    raise ValueError('terminal custody is incomplete: ancestry, evidence and stable inventory are not verified; finalize remains held')
