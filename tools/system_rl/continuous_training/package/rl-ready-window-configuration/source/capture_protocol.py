"""Offline request/response capture contract. No transport, tokenizer or model imports."""
from __future__ import annotations

import argparse
import base64
import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import uuid

FIELDS = (
    'prompt_token_ids', 'action_token_ids', 'behavior_logprobs', 'action_mask',
    'behavior_policy_version', 'adapter_vector', 'sampling_distribution',
    'processor_manifest', 'effective_audio_lengths', 'attention_mask', 'position_ids',
    'tokenizer_manifest', 'audio_features', 'feature_mask', 'probability_semantics',
)
SAMPLING = dict(temperature=1.0, top_p=1.0, top_k=0, min_p=0.0,
                presence_penalty=0.0, frequency_penalty=0.0, repetition_penalty=1.0,
                min_tokens=0, ignore_eos=False, n=1, watermarking=False)
OBSERVERS = dict(logprobs=True, top_logprobs=0, return_token_ids=True,
                 return_tokens_as_token_ids=True, stream=False)
REMOVE = ('structured_outputs', 'response_format', 'logit_bias', 'allowed_token_ids',
          'bad_words', 'stop', 'stop_token_ids', 'logits_processors',
          'truncate_prompt_tokens', 'thinking_token_budget', 'vllm_xargs',
          'logprob_token_ids', 'prompt_logprobs')


def require(ok, message):
    if not ok:
        raise ValueError(message)


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode()


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def digest(obj):
    return sha(canonical(obj))


def pin(path):
    p = Path(path).resolve()
    raw = p.read_bytes()
    return dict(path=str(p), sha256=sha(raw), bytes=len(raw))


def read_ref(ref):
    raw = Path(ref['path']).read_bytes()
    require(sha(raw) == ref['sha256'], 'reference SHA mismatch: ' + ref['path'])
    require(ref.get('bytes', len(raw)) == len(raw), 'reference length mismatch')
    value = json.loads(raw)
    for key in ref.get('pointer', []):
        value = value[key]
    return value


def local_storage(path, budget=64 * 1024**2):
    p = Path(path).resolve()
    require(p.is_dir(), 'create output parent explicitly first')
    # Longest real mountpoint handles symlinks and bind mounts via mountinfo.
    mounts = []
    for line in Path('/proc/self/mountinfo').read_text().splitlines():
        a, b = line.split(' - ', 1)
        parts = a.split()
        mount = Path(re.sub(r'\\([0-7]{3})', lambda m: chr(int(m[1], 8)), parts[4]))
        if p == mount or mount in p.parents:
            mounts.append((len(str(mount)), b.split()[0], parts[5]))
    _, fs, opts = max(mounts)
    require(fs in ('ext4', 'xfs', 'btrfs') and 'ro' not in opts.split(','),
            'output must be writable real local ext4/xfs/btrfs')
    s = os.statvfs(p)
    free, total = s.f_bavail * s.f_frsize, s.f_blocks * s.f_frsize
    require(free >= 20 * 1024**3 + budget and free / total >= .1,
            'local free space below reserve + workload budget')
    require(s.f_files > 0 and s.f_favail / s.f_files >= .05, 'local inode reserve')
    return dict(filesystem=fs, available_bytes=free, available_fraction=free / total,
                available_inode_fraction=s.f_favail / s.f_files, budget_bytes=budget)


def commit(path, raw):
    """Exclusive immutable output; sync bytes then atomic link and directory fsync."""
    path = Path(path)
    local_storage(path.parent, len(raw) + 64 * 1024**2)
    temp = path.parent / ('.capture-' + uuid.uuid4().hex)
    with temp.open('xb') as f:
        os.chmod(temp, 0o600)
        f.write(raw)
        f.flush()
        os.fsync(f.fileno())
    # link fails if destination exists; no overwrite of an earlier request/result.
    os.link(temp, path)
    temp.unlink()
    fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return pin(path)


PLAIN_PREFIX = 'instruct_plain_v1'
EMPTY_THINK = '<think>\n\n</think>\n\n'
SCHEMA_PROMPT = 'schema_in_prompt_v1'
SCHEMA_USER = 'schema_before_audio_v1'


def output_contract_mode(config, node=None):
    mode = config.get('output_contract', 'legacy')
    if isinstance(mode, dict):
        require(set(mode) == {'P', 'S1', 'S2', 'D'}, 'all node output modes must be explicit')
        for value in mode.values():
            require(isinstance(value, str) and value in ('legacy', SCHEMA_PROMPT, SCHEMA_USER),
                    'unknown per-node output contract')
        if node is None:
            return mode
        require(node in mode, 'known output-contract node required')
        return mode[node]
    require(mode in ('legacy', SCHEMA_PROMPT, SCHEMA_USER), 'unknown output contract')
    return mode


def contract_messages(wire, config, node=None):
    """Keep removed decoder constraints visible as explicit input instructions.

    The schema is the original business schema, never a reference answer.
    Sampling remains untransformed. Actor/reference consume these same messages.
    Nodes without a JSON response schema retain their original output contract.
    """
    messages = copy.deepcopy(wire['messages'])
    mode = output_contract_mode(config, node)
    require(isinstance(mode, str), 'per-node contract requires packet stage')
    if mode == 'legacy':
        return messages
    response_format = wire.get('response_format')
    if response_format is None:
        require(not wire.get('structured_outputs'),
                'structured_outputs needs an explicit registered prompt adapter')
        return messages
    require(isinstance(response_format, dict) and response_format.get('type') == 'json_schema',
            'schema prompt requires original json_schema response_format')
    definition = response_format.get('json_schema')
    require(isinstance(definition, dict) and isinstance(definition.get('schema'), dict)
            and bool(definition['schema']), 'missing original output schema')
    schema = canonical(definition['schema']).decode()
    required_fields = definition['schema'].get('required', [])
    require(isinstance(required_fields, list) and all(isinstance(x, str) for x in required_fields),
            'schema required fields must be strings')
    required_instruction = ''
    if required_fields:
        required_instruction = (' Required top-level fields: ' + ', '.join(required_fields) +
            '. Include every required field even when its array is empty ([]). '
            'An empty array is not permission to omit its field. ')
    instruction = ('\n\nOutput contract: return exactly one JSON value satisfying the schema below. '
        'Use double quotes for JSON strings and object keys; use JSON null/true/false. '
        'Do not add Markdown fences, explanations, or any text before or after the JSON. '
        'Use the exact field names in the output schema. When copying evidence identifiers, '
        'copy their values into the required output fields; input field names do not replace '
        'output field names.' + required_instruction +
        ' The schema specifies output structure, not an answer.\n' + schema)
    if mode == SCHEMA_USER:
        require(messages and messages[-1].get('role') == 'user', 'final user turn required')
        content = messages[-1].get('content')
        if isinstance(content, str):
            messages[-1]['content'] += instruction
        else:
            require(isinstance(content, list), 'registered multimodal user content required')
            positions = [i for i, part in enumerate(content) if part.get('type') == 'input_audio']
            require(len(positions) == 1 and positions[0] == len(content)-1,
                    'preserve original single final audio position')
            content.insert(positions[0], dict(type='text', text=instruction.lstrip()))
        return messages
    systems = [i for i, message in enumerate(messages) if message.get('role') == 'system']
    require(len(systems) <= 1, 'ambiguous multiple system messages')
    if systems:
        index = systems[0]
        require(isinstance(messages[index].get('content'), str), 'system contract must be text')
        messages[index]['content'] += instruction
    else:
        messages.insert(0, dict(role='system', content=instruction.lstrip()))
    return messages


def prefix_mode(config):
    mode = config.get('assistant_prefix', 'legacy_off')
    require(mode in ('legacy_off', PLAIN_PREFIX), 'unknown assistant prefix contract')
    return mode


def render_prompt(processor, messages, wire):
    """Render the exact OFF input on the actor/reference side.

    The HTTP equivalent uses an empty final assistant continuation. Rendering
    the original user turn and removing ONLY the known template suffix avoids
    processor versions that do not implement continue_final_message. This is
    an explicit input-contract change, never a modification of model outputs.
    """
    require(wire.get('chat_template_kwargs', {}).get('enable_thinking', False) is False,
            'Instruct OFF required')
    continuation = wire.get('continue_final_message', False)
    generation = wire.get('add_generation_prompt', True)
    if continuation:
        require(generation is False and messages[-1] == dict(role='assistant', content='')
                and len(messages) >= 2 and messages[-2]['role'] == 'user',
                'only registered empty assistant continuation supported')
        prompt = processor.apply_chat_template(messages[:-1], tokenize=False,
                                               add_generation_prompt=True, enable_thinking=False)
        require(prompt.endswith('<|im_start|>assistant\n' + EMPTY_THINK),
                'official Instruct template suffix changed')
        return prompt[:-len(EMPTY_THINK)]
    require(generation is True, 'unregistered generation prefix')
    return processor.apply_chat_template(messages, tokenize=False,
                                         add_generation_prompt=True, enable_thinking=False)


def validate_sampling(config):
    prefix_mode(config)
    output_contract_mode(config)
    require(config['sampling'] == SAMPLING, 'only registered untransformed sampling supported')
    require(config['observers'] == OBSERVERS, 'observer profile mismatch')
    require(config['remove_fields'] == list(REMOVE), 'undeclared transform profile')


def validate_profile(config):
    validate_sampling(config)
    evidence = read_ref(config['http_source_ref'])
    files = {x['path'].split('/vllm/', 1)[1]: x for x in evidence}
    for x in evidence:
        require(sha(x['text'].encode()) == x['sha256'], 'embedded source SHA mismatch')
    protocol = files['entrypoints/openai/chat_completion/protocol.py']['text']
    serving = files['entrypoints/openai/chat_completion/serving.py']['text']
    if prefix_mode(config) == PLAIN_PREFIX:
        for name in ('add_generation_prompt', 'continue_final_message'):
            require(re.search(r'\b' + name + r'\s*:', protocol) is not None,
                    'installed HTTP lacks prefix field: ' + name)
    for name in OBSERVERS:
        require(re.search(r'\b' + name + r'\s*:', protocol) is not None,
                'unsupported installed HTTP field: ' + name)
    require('self.top_logprobs\n' in protocol and 'if self.logprobs' in protocol,
            'HTTP to SamplingParams mapping absent')
    require('as_list(output.token_ids)' in serving and 'final_res.prompt_token_ids' in serving,
            'actual token IDs response mapping absent')
    return files


def candidate(packet, config, identity, packet_ref=None):
    validate_profile(config)
    return _build_candidate(packet,config,identity,packet_ref)


def resident_draw_packet(packet,profile,draw,replicate,root_seed,run_id,boot_id):
    node=packet['stage'];branch=packet['branch'];group=draw['group_id'];eid=group+':e'+str(replicate)
    seed=int(digest(dict(seed=root_seed,draw=draw['draw_index'],replicate=replicate,node=node,branch=branch))[:15],16)
    identity=dict(group_id=group,episode_id=eid,node=node,fold=branch if node=='S1' else None,
                  attempt_id=eid,replicate=replicate,seed=seed,parents=[],run_id=run_id,
                  boot_id=boot_id,query_id=draw['record']['sample_id'],split='TRAIN')
    if node=='S2':
        identity.update(slot_type=branch,parents=[packet['frozen_s1_request_id']])
    return resident_packet(packet,profile,identity)


def resident_packet(packet,config,identity):
    validate_sampling(config)
    require(identity['split']=='TRAIN' and identity['node']==packet['stage'] and packet['stage'] in ('S1','S2'),'unexpected resident target')
    if packet['stage']=='S2':
        require(packet['allowed_types']==[packet['branch']] and identity.get('parents')==[packet['frozen_s1_request_id']]
                and bool(packet['frozen_s1_request_id']), 'S2 requires its actual frozen S1 parent')
    c=_build_candidate(packet,config,identity,None)
    return dict(packet,wire=c['wire'],wire_sha256=c['wire_sha256'],request_id=c['request_id'],
                fresh_capture_identity=identity,sampling_config_hash=c['sampling_config_hash'],original_packet=packet)


def _build_candidate(packet,config,identity,packet_ref):
    require(packet['stage'] in ('P', 'S1', 'S2', 'D'), 'unknown node')
    old = packet['wire']
    require(digest(old) == packet['wire_sha256'], 'prepared wire SHA mismatch')
    require(old.get('model') == 'qwen3-omni-30b-a3b-instruct', 'business model mismatch')
    require(type(old.get('max_tokens')) is int and old['max_tokens'] > 0, 'missing business output cap')
    template = old.get('chat_template_kwargs', {})
    require(isinstance(template, dict), 'template kwargs must be an object')
    require('enable_thinking' not in template or template['enable_thinking'] is False,
            'explicit boolean thinking OFF required')
    require(packet.get('thinking_policy', {}).get('enable_thinking') is not True, 'thinking policy')
    require(not old.get('tools') and old.get('tool_choice', 'none') == 'none', 'tool transformations unsupported')
    require(not old.get('use_beam_search') and not old.get('echo'), 'beam/echo unsupported')
    allowed_wire = set(SAMPLING) | set(OBSERVERS) | set(REMOVE) | {
        'model', 'messages', 'max_tokens', 'seed', 'parallel_tool_calls', 'tool_choice',
        'chat_template_kwargs', 'use_beam_search', 'echo', 'tools',
    }
    require(not set(old) - allowed_wire, 'unsupported wire options: ' + str(sorted(set(old) - allowed_wire)))
    required = ('group_id', 'episode_id', 'node', 'fold', 'attempt_id', 'replicate',
                'seed', 'parents', 'run_id', 'boot_id', 'query_id', 'split')
    require(all(k in identity for k in required), 'incomplete call identity')
    require(identity['node'] == packet['stage'], 'node identity mismatch')
    for k in ('group_id', 'episode_id', 'attempt_id', 'run_id', 'boot_id', 'query_id'):
        require(isinstance(identity[k], str) and bool(identity[k]), 'empty ' + k)
    require(type(identity['seed']) is int and 0 <= identity['seed'] < 2**63, 'seed')
    require(type(identity['replicate']) is int and identity['replicate'] >= 0, 'replicate')
    require(identity['split'] in ('TRAIN', 'DEV', 'TEST'), 'official split required')
    require(identity['parents'] is None or isinstance(identity['parents'], list), 'parents')
    if packet['stage'] in ('P', 'S1'):
        require(identity['parents'] == [], 'P/S1 must remain independent roots')
    if packet['stage'] == 'S1':
        require(identity['fold'] == packet['branch'], 'S1 fold mismatch')
    else:
        require(identity['fold'] is None, 'fold only for S1')
    if packet['stage'] == 'S2':
        require(identity.get('slot_type') == packet.get('branch') and identity['slot_type'], 'S2 slot_type')
    wire = copy.deepcopy(old)
    expected_messages = contract_messages(old, config, packet['stage'])
    wire['messages'] = copy.deepcopy(expected_messages)
    for k in REMOVE:
        wire.pop(k, None)
    wire.update(config['sampling'])
    wire.update(config['observers'])
    wire['seed'] = identity['seed']
    # Pin the existing business OFF policy on every actual request, including
    # historical packets that relied on service defaults. Preserve other kwargs.
    wire['chat_template_kwargs'] = dict(template, enable_thinking=False)
    if prefix_mode(config) == PLAIN_PREFIX:
        require(wire['messages'] and wire['messages'][-1]['role'] == 'user',
                'plain Instruct prefix requires original final user turn')
        wire['messages'].append(dict(role='assistant', content=''))
        wire.update(add_generation_prompt=False, continue_final_message=True)
    differences = []
    for k in sorted(set(old) | set(wire)):
        if (k in old) != (k in wire) or old.get(k) != wire.get(k):
            differences.append(dict(field=k, before_present=k in old, after_present=k in wire,
                                    before=old.get(k), after=wire.get(k)))
    allowed = set(SAMPLING) | set(OBSERVERS) | set(REMOVE) | {'seed', 'chat_template_kwargs'}
    if prefix_mode(config) == PLAIN_PREFIX:
        allowed |= {'messages', 'add_generation_prompt', 'continue_final_message'}
    if output_contract_mode(config, packet['stage']) != 'legacy':
        allowed.add('messages')
    require(all(x['field'] in allowed for x in differences), 'undeclared mutation')
    original_messages = wire['messages'][:-1] if prefix_mode(config) == PLAIN_PREFIX else wire['messages']
    require(original_messages == expected_messages and wire['max_tokens'] == old['max_tokens'],
            'undeclared prompt/audio/output budget change')
    sampling_hash = digest(dict(sampling=config['sampling'], seed=identity['seed'],
                                removed_fields=list(REMOVE), engine_required=config['engine_required']))
    identity = copy.deepcopy(identity)
    request_id = 'rollout-candidate-' + digest(dict(identity=identity,
        parent_request_id=packet['request_id'], wire_sha256=digest(wire),
        sampling_config_hash=sampling_hash, config_hash=digest(config)))
    return dict(schema='rollout-capture-candidate-v1', status='CANDIDATE_CPU_ONLY',
                dispatch_allowed=False, training_ready=False, training_use='analysis_only',
                identity=identity, request_id=request_id, parent_request_id=packet['request_id'],
                parent_wire_sha256=packet['wire_sha256'], parent_packet_ref=packet_ref,
                config_hash=digest(config), config=config, sampling_config_hash=sampling_hash,
                wire_sha256=digest(wire), wire=wire, differences=differences,
                target_http_supported=None,
                blockers=['target Ascend HTTP source parity not witnessed',
                          'effective engine/sampler/policy/processor evidence absent',
                          'no dispatch authorization; baseline greedy not promoted'])


def token_ids(value, name):
    require(value is None or isinstance(value, list) and
            all(type(x) is int and x >= 0 for x in value), 'invalid ' + name)
    return value


def adapt_response(raw, call, receipt, provenance, effective=None, hook_ref=None):
    """raw bytes + immutable call receipt; historical calls may lack new candidate metadata."""
    require(provenance in ('synthetic', 'historical_paid', 'current_paid'), 'explicit provenance')
    for k in ('request_id', 'wire_sha256', 'attempt_id', 'run_id', 'boot_id'):
        require(k in receipt, 'missing receipt ' + k)
    require(receipt.get('response_sha256') == sha(raw), 'receipt/raw response SHA mismatch')
    require(receipt['request_id'] == call['request_id'] and
            receipt['wire_sha256'] == call['wire_sha256'], 'call/receipt identity mismatch')
    if 'identity' in call:
        require(all(receipt[k] == call['identity'][k] for k in ('attempt_id', 'run_id', 'boot_id')),
                'attempt custody mismatch')
        require(digest(call['wire']) == call['wire_sha256'], 'candidate wire mutated')
    fields = dict.fromkeys(FIELDS)
    issues = []
    response = None
    try:
        response = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        issues.append('raw response is not JSON')
    choice = None
    if isinstance(response, dict) and response.get('choices'):
        require(len(response['choices']) == 1, 'multi-choice needs explicit per-choice adapter')
        choice = response['choices'][0]
        require(choice.get('index') == 0, 'unexpected choice index')
        expected = call.get('wire', {}).get('model')
        require(expected is None or response.get('model') == expected, 'actual service model differs')
        fields['prompt_token_ids'] = token_ids(response.get('prompt_token_ids'), 'input IDs')
        fields['action_token_ids'] = token_ids(choice.get('token_ids'), 'action IDs')
    else:
        issues.append('no observed completion; no fabricated action/zero cost')
    api = choice.get('logprobs') if choice else None
    rows = api.get('content') if isinstance(api, dict) else None
    ids = fields['action_token_ids']
    api_values = None
    if rows is not None:
        require(isinstance(rows, list), 'invalid API logprobs content')
        api_values = [x.get('logprob') for x in rows]
        if ids is None:
            issues.append('logprobs lack actual action token IDs')
        else:
            require(len(ids) == len(rows), 'token/logprob count mismatch')
            # Only token_id wire placeholders prove per-position alignment here.
            for i, row in enumerate(rows):
                match = re.fullmatch(r'token_id:(\d+)', row.get('token', ''))
                require(match is not None and int(match[1]) == ids[i], 'logprob token ID alignment missing')
            exact = []
            for value in api_values:
                if value is None or value == -9999:
                    exact.append(None)
                    issues.append('missing or HTTP-clamped logprob; exact sampler hook required')
                else:
                    require(type(value) in (int, float) and math.isfinite(value) and value <= 0,
                            'invalid sampled logprob')
                    exact.append(value)
            # Engine mode cannot be inferred from HTTP response/config request.
            if effective is not None:
                require(effective['request_id'] == call['request_id'] and
                        effective['wire_sha256'] == call['wire_sha256'], 'effective evidence identity')
                require(effective['sampling_config_hash'] == call.get('sampling_config_hash'),
                        'effective sampling hash')
                observed = read_ref(effective['evidence_ref'])
                require(observed.get('provenance') == provenance, 'effective witness provenance mismatch')
                require(observed['request_id'] == call['request_id'] and
                        observed['wire_sha256'] == call['wire_sha256'], 'effective witness call')
                require(all(observed.get(k) == effective[k] for k in
                            ('sampling_config_hash', 'logprobs_mode', 'untransformed_distribution')),
                        'effective witness mismatch')
                mode = effective['logprobs_mode']
                require(mode in ('raw_logprobs', 'processed_logprobs'), 'probabilities required, not logits')
                fields['probability_semantics'] = dict(mode=mode, source='sampled_HTTP',
                    exact=False if None in exact else True, effective_evidence=effective['evidence_ref'])
                if mode == 'processed_logprobs' or effective['untransformed_distribution'] is True:
                    fields['behavior_logprobs'] = exact
                else:
                    issues.append('raw probabilities do not establish transformed behavior distribution')
            else:
                issues.append('raw/processed mode and effective behavior distribution unknown')
    if ids is not None:
        fields['action_mask'] = [1] * len(ids)
    hook = None
    if hook_ref is not None:
        hook = read_ref(hook_ref)
        require(hook.get('eos_observed') in (None, True, False), 'invalid EOS evidence')
        require(hook.get('eos_token_id') is None or type(hook['eos_token_id']) is int,
                'invalid EOS token ID')
        for key in ('request_id', 'wire_sha256', 'attempt_id', 'run_id', 'boot_id'):
            require(hook.get(key) == receipt[key], 'hook custody mismatch ' + key)
        require(hook.get('response_sha256') == sha(raw), 'hook response binding')
        require(hook.get('provenance') == provenance, 'hook provenance mismatch')
        require(hook.get('sampling_config_hash') == call.get('sampling_config_hash'), 'hook config mismatch')
        supplied = hook['training_fields']
        require(not set(supplied) - set(FIELDS), 'unknown training hook fields')
        for name, value in supplied.items():
            if value is None:
                continue
            if name in ('prompt_token_ids', 'action_token_ids'):
                token_ids(value, name)
            if fields[name] is not None:
                require(fields[name] == value, 'HTTP/hook evidence conflict: ' + name)
            fields[name] = value
        for ref in hook.get('artifact_refs', []):
            require(pin(ref['path']) == {k: ref[k] for k in ('path', 'sha256', 'bytes')},
                    'hook artifact pin mismatch')
        action = fields['action_token_ids']
        probs = fields['behavior_logprobs']
        if probs is not None:
            require(action is not None and len(probs) == len(action), 'hook probability/action shape')
            require(all(type(v) in (int, float) and math.isfinite(v) and v <= 0 for v in probs),
                    'hook invalid sampled probability')
            semantics = fields['probability_semantics']
            require(semantics is not None and semantics.get('source') == 'sampler_hook' and
                    semantics.get('mode') in ('raw_logprobs', 'processed_logprobs') and
                    (semantics['mode'] == 'processed_logprobs' or
                     semantics.get('untransformed_distribution') is True), 'hook probability semantics')
        mask = fields['action_mask']
        if mask is not None:
            require(action is not None and mask == [1] * len(action), 'hook action mask')
        if hook.get('eos_observed') is True:
            require(action and type(hook.get('eos_token_id')) is int and
                    action[-1] == hook['eos_token_id'] and choice is not None and
                    choice.get('finish_reason') != 'length',
                    'EOS must be observed last sampled token, never appended on length')
    if call.get('sampling_config_hash') and fields['sampling_distribution'] is None:
        fields['sampling_distribution'] = dict(declared_config_hash=call['sampling_config_hash'],
                                                effective_verified=effective is not None)
    finish = choice.get('finish_reason') if choice else None
    stop = choice.get('stop_reason') if choice else None
    if finish == 'length':
        issues.append('length termination retained without added EOS')
    return dict(schema='rollout-response-capture-v1', provenance=provenance,
        request_id=call['request_id'], wire_sha256=call['wire_sha256'], receipt=receipt,
        identity=call.get('identity'), response_call_id=response.get('id') if isinstance(response, dict) else None,
        raw_output=dict(encoding='base64', data=base64.b64encode(raw).decode(), sha256=sha(raw), bytes=len(raw)),
        raw_api_logprobs=api, api_sampled_logprobs=api_values,
        raw_business_message=choice.get('message') if choice else None,
        parsed_output=None, rails_output=None, finish_reason=finish, stop_reason=stop,
        eos_observed=hook.get('eos_observed') if hook else None,
        eos_token_id=hook.get('eos_token_id') if hook else None, hook_ref=hook_ref,
        usage=response.get('usage') if isinstance(response, dict) else None,
        training_fields=fields, missing_fields=[k for k,v in fields.items() if v is None], issues=issues,
        training_ready=False, training_use='analysis_only',
        blockers=['full processor/features/masks/positions and policy/source closure not verified',
                  'complete fresh group, reward, TRAIN admission and provenance remain external gates'])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('prepare')
    p.add_argument('--config', required=True)
    p.add_argument('--output-dir', required=True)
    p = sub.add_parser('response')
    for name in ('call', 'receipt', 'raw', 'output'):
        p.add_argument('--' + name, required=True)
    p.add_argument('--effective')
    p.add_argument('--hook-ref', help='JSON reference to sealed sampler/processor hook event')
    p.add_argument('--provenance', required=True, choices=('synthetic', 'historical_paid', 'current_paid'))
    args = parser.parse_args()
    if args.command == 'prepare':
        config = json.loads(Path(args.config).read_bytes())
        local_storage(args.output_dir)
        closure = read_ref(config['source_closure_ref'])
        require(closure.get('status') == 'CLOSED_IMMUTABLE', 'prepared source closure must be sealed')
        refs = []
        for index, source in enumerate(config['inputs']):
            packet = read_ref(source['packet_ref'])
            result = candidate(packet, config['profile'], source['identity'], source['packet_ref'])
            refs.append(commit(Path(args.output_dir) / f'{index}.candidate.private.json', canonical(result)))
        commit(Path(args.output_dir) / 'COMPLETE.json', canonical(dict(status='CPU_CANDIDATES_ONLY',
               config=pin(args.config), candidates=refs, dispatch_allowed=False)))
    else:
        result = adapt_response(Path(args.raw).read_bytes(), json.loads(Path(args.call).read_bytes()),
                                json.loads(Path(args.receipt).read_bytes()), args.provenance,
                                json.loads(Path(args.effective).read_bytes()) if args.effective else None,
                                json.loads(Path(args.hook_ref).read_bytes()) if args.hook_ref else None)
        commit(args.output, canonical(result))


if __name__ == '__main__':
    main()
