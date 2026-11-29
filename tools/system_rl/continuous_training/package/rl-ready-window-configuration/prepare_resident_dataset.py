"""Project only the locked node roster and its actual conditioning assets for a read-only mount."""
import argparse
import base64
import hashlib
import io
import json
from pathlib import Path
import tarfile


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def check(ok, why):
    if not ok:
        raise ValueError(why)


def archive(config, stream):
    cfg=json.loads(config.read_bytes())
    roots={k:Path(v).resolve(strict=True) for k,v in cfg['logical_roots'].items()}
    check(all(k.isidentifier() for k in roots) and len(set(roots.values()))==len(roots),'invalid mount roles')
    seen={}; size=0
    with tarfile.open(fileobj=stream,mode='w|') as tar:
        def put(name,data):
            info=tarfile.TarInfo(name);info.size=len(data);info.mode=0o600
            tar.addfile(info,io.BytesIO(data))
        def take(ref,*,as_json=True):
            nonlocal size
            p=Path(ref['path'])
            match=[(k,p.relative_to(root)) for k,root in roots.items() if p.is_relative_to(root)]
            check(len(match)==1 and p==p.resolve(strict=True),'unmapped or ambiguous data input')
            role,rel=match[0];key=str(Path(role)/rel)
            data=p.read_bytes()
            check(len(data)==ref['bytes'] and sha(data)==ref['sha256'],'locked input changed: '+key)
            if key not in seen:
                put(key,data);seen[key]=ref['sha256'];size+=len(data)
            else:check(seen[key]==ref['sha256'],'input changed between records')
            return json.loads(data) if as_json else data
        ds=take(cfg['dataset_ref']);sel=take(ds['selected_ref']);screen=take(ds['screen_ref'])
        check(ds['schema']=='frozen-sampled-query-dataset-v1' and not ds['fresh_actions']
              and sel['schema']=='reference-query-selection-v1' and sel['historical_actions_are_behavior'] is False
              and ds['sampling']['node']==cfg.get('node','S1') and ds['sampling']['node'] in ('S1','S2') and ds['sampling']['split']=='TRAIN'
              and screen['node']==ds['sampling']['node'] and len(sel['draws'])==ds['count']==cfg.get('branches',cfg.get('recordings')),'unexpected dataset')
        if screen['node']=='S2':
            check(screen['inputs_ref']==ds['statistics']['inputs_ref'] and screen['frozen_upstream_ref']==ds['phase_frozen_upstream_ref'],'conflicting frozen S1 source')
            wires=take(screen['inputs_ref']);supply=take(screen['frozen_upstream_ref'])
            check(wires['supply_ref']==screen['frozen_upstream_ref'] and wires['branches']==supply['counts']['slot_branches']==screen.get('candidate_count',ds['count']),'wrong slot release')
            if 'measured_sample_ref' in ds:
                receipt=take(ds['measured_sample_ref'])
                check(receipt['candidate']==ds['candidate_dataset_ref'] and receipt['sample_refs']==[d['record_ref'] for d in sel['draws']], 'changed measured sample')
        ids=set();recordings=set()
        for index,row in enumerate(sel['draws']):
            rec=take(row['record_ref']);origin=take(row['recording_origin_ref']);obs=take(rec['screen_observation_ref'])
            packet=take(rec['online']['node_input_ref']);binding=packet['source_binding'];rid=rec['recording_ref_id']
            check(row['draw_index']==index and (rid if screen['node']=='S1' else (rid,packet['branch'])) not in ids and rec['split']==origin['split']==obs['split']==binding['split']=='TRAIN'
                  and not rec['synthetic_fixture'] and origin['recording_ref_id']==obs['reference_id']==binding['reference_id']==rid
                  and rec['source_id']==binding['source_id']==obs['source_id']==origin['source_id']
                  and packet['sample_id']==obs['sample_id']==rec['sample_id'] and obs['packet_ref']==rec['online']['node_input_ref']
                  and packet['stage']==obs['node']==screen['node'] and
                  (obs['fold'] if screen['node']=='S1' else obs['slot_type'])==packet['branch']
                  and obs['source_wire']==packet['wire_sha256']
                  and sha(json.dumps(packet['wire'],ensure_ascii=False,allow_nan=False,sort_keys=True,separators=(',',':')).encode())==packet['wire_sha256'],
                  'recording/fold/identity differs at row '+str(index))
            if screen['node']=='S2':
                check(take(obs['s1_response_ref'])['request_id']==obs['s1_request_id'],'wrong frozen parent')
            ids.add(rid if screen['node']=='S1' else (rid,packet['branch']));recordings.add(rid);audio=take(origin['audio_ref'],as_json=False)
            parts=[v for m in packet['wire']['messages'] if isinstance(m['content'],list) for v in m['content'] if v['type']=='input_audio']
            check(len(parts)==1 and base64.b64decode(parts[0]['input_audio']['data'],validate=True)==audio and not origin.get('context_audio_refs'),
                  'unexpected or different audio')
        info=dict(schema='resident-'+screen['node'].lower()+'-locked-inputs-v1',dataset_ref=cfg['dataset_ref'],selected_ref=ds['selected_ref'],
                  logical_roots=cfg['logical_roots'],recordings=len(recordings),bytes=size,files=seen)
        if screen['node']=='S2':
            check(len(recordings)==ds['statistics']['recordings']==cfg['recordings'],'wrong distinct recording count')
            info.update(branches=len(ids))
        put('INPUTS.json',json.dumps(info,sort_keys=True).encode())
    return info


def verify(directory, expected):
    root=directory.resolve(strict=True)
    inventory=json.loads((root/'INPUTS.json').read_bytes())
    check(inventory['schema'] in ('resident-s1-locked-inputs-v1','resident-s2-locked-inputs-v1') and inventory['dataset_ref']['sha256']==expected,
          'wrong projected dataset')
    for key,hash_ in inventory['files'].items():
        path=root/key
        check(path.is_relative_to(root) and '..' not in path.parts and path.resolve(strict=True)==path
              and sha(path.read_bytes())==hash_,'invalid projected member: '+key)
    return {k:inventory[k] for k in ('recordings','bytes','dataset_ref')}|{'files':len(inventory['files'])}


if __name__=='__main__':
    import sys
    p=argparse.ArgumentParser();cmd=p.add_subparsers(dest='action',required=True)
    a=cmd.add_parser('pack');a.add_argument('config',type=Path)
    a=cmd.add_parser('verify');a.add_argument('directory',type=Path);a.add_argument('dataset_sha256')
    a=p.parse_args()
    if a.action=='pack':archive(a.config,sys.stdout.buffer)
    else:print(json.dumps(verify(a.directory,a.dataset_sha256),sort_keys=True))
