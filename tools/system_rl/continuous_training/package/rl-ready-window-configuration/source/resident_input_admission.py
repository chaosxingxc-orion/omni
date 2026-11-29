"""Admission for an actor-local rollout: verify the input roster, not future actions."""
import json
from pathlib import Path


def admission_input(cfg):
    g=cfg['generation']
    name=g.get('rollout_backend')
    if name not in (None,'resident_hf'):
        raise ValueError('unknown rollout backend')
    if name=='resident_hf':
        if 'generation_inventory_ref' in g or not cfg.get('continuous_actor'):
            raise ValueError('resident sampling requires original resident owner and ungenerated inputs')
        return 'dataset_ref',g['dataset_ref']
    return 'generation_inventory_ref',g['generation_inventory_ref']


def validate(spec, read, pin):
    _,ref=admission_input(spec)
    g=spec['generation'];ds=read(ref);selection=read(ds['selected_ref']);report=read(g['alignment_ref'])
    groups=ds['specification']['queries_per_cohort'];G=g['episodes_per_recording'];b=spec['actor_batch']
    if (not spec['formal_sampled'] or ds['schema']!='frozen-sampled-query-dataset-v1' or ds['fresh_actions'] is not False
            or selection['historical_actions_are_behavior'] is not False or ds['sampling']['node']!='S1'
            or ds['sampling']['split']!='TRAIN' or ds['sampling']['replacement']!='forbid'
            or ds['count']!=len(selection['draws']) or ds['count']!=selection['unique_records'] or ds['count']%groups
            or groups*G!=len(spec['devices'])*b['microbatch_per_card']*b['gradient_accumulation_steps']
            or report['schema']!='resident-hf-s1-alignment-v1' or report['passed'] is not True
            or not 0<=report['max_abs']<=report['threshold']<=g['same_action_max_abs']
            or report['actor_batch']!=b or report['devices']!=spec['devices'] or report['recordings']!=groups
            or report['trajectories']!=groups*G or report['actions']<groups*G
            or report['model']!=g['model']['name'] or report['weights_sha256']!=g['initial_adapter_sha256']):
        raise ValueError('dataset geometry, initial policy or alignment evidence differs')
    if 'initial_actor' in spec and spec['initial_actor']['assets']['adapter_model.safetensors']['sha256']!=report['weights_sha256']:
        raise ValueError('initial actor differs from qualified adapter')
    for n in ('worker_dp8.py','validate_npu.py','forward.py'):
        if report['source_pins'][n]!=spec['source_pins'][n]:
            raise ValueError('changed trained arithmetic: '+n)
    for n in ('lora_row_precision.py','retained_attention_candidate.py','retained_expert_candidate.py',
              'retained_kv_candidate.py','retained_router_candidate.py','actor_arithmetic.py'):
        if report['files'][n]!=spec['files'][n]:
            raise ValueError('changed qualified operator: '+n)
    # Every record and source waveform has been checked by the one-time input
    # publisher. Bind its immutable receipt and read a real first and last fold
    # from the final container namespace to detect a wrong or shadowed mount.
    inventory=read(g['input_inventory_ref'])
    if inventory['dataset_ref']!=ref or inventory['recordings']!=ds['count']:
        raise ValueError('staged dataset differs from the selected training population')
    for item in (selection['draws'][0],selection['draws'][-1]):
        rec=read(item['record_ref']);packet=read(rec['online']['node_input_ref'])
        origin=read(item['recording_origin_ref']);obs=read(rec['screen_observation_ref'])
        if (pin(origin['audio_ref'])['sha256']!=origin['audio_ref']['sha256'] or
                packet['stage']!='S1' or obs['fold']!=packet['branch'] or obs['reference_id']!=rec['recording_ref_id']
                or packet['source_binding']['reference_id']!=origin['recording_ref_id']):
            raise ValueError('training container cannot resolve selected recording and fold')
    return dict(groups=groups,recordings=ds['count'],windows=ds['count']//groups,
                input_files=len(inventory['files']),alignment_max_abs=report['max_abs'],backend='resident_hf')
