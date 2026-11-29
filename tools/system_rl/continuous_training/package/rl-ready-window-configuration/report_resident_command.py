"""Read-only timing ledger from one real resident actor command on its own clock."""
import argparse
import json
from pathlib import Path


def read(path):
    return json.loads(path.read_bytes())


def decode_waves(paths, intent, ranks, siblings):
    """Full waves of the resident single-prompt-per-rank sampler. Never export tokens."""
    last = intent.stat().st_mtime_ns
    waves = []
    for start in range(0, len(paths), ranks):
        wave = paths[start:start+ranks]
        if len(wave) != ranks or not all(p.is_file() for p in wave):
            break  # partial tail uses donor ranks; avoid a misleading capacity estimate
        lengths = []
        for p in wave:
            group = read(p)['episodes']
            if len(group) != siblings or any(len(e['calls']) != 1 for e in group):
                raise ValueError('unexpected rollout group geometry')
            lengths.extend(len(e['calls'][0]['token_ids']) for e in group)
        if min(lengths) < 1:
            raise ValueError('empty sampled action')
        stop = max(p.stat().st_mtime_ns for p in wave)
        if stop < last:
            raise ValueError('wave completion time reversed')
        waves.append(dict(wave=len(waves)+1, seconds=(stop-last)/1e9,
                          max_actions=max(lengths), action_tokens=sum(lengths),
                          effective_decode_rows=sum(lengths)-len(lengths),
                          scheduled_decode_rows=len(lengths)*(max(lengths)-1)))
        last = stop
    return waves


def observe(hot, sequence, *, with_decode_waves=False):
    exchange=hot/'resident'
    owner=read(exchange/'OWNER.json')
    root=exchange/'results'/f'{sequence:06d}'
    cfg=read(hot.parent/'TRAIN.local.json')
    local=cfg['generation'].get('rollout_backend')=='resident_hf'
    command_path=root/'COMMAND-INTENT.json'
    cmd=read(command_path)['command'] if command_path.is_file() or not local else None
    if ((cmd is not None and (cmd['run_id']!=owner['run_id'] or cmd['sequence']!=sequence)) or
            len(owner['objects'])!=8 or len({row[0] for row in owner['objects']})!=8):
        raise ValueError('unexpected actor command or rank owners')
    stamps=[]
    def add(name, paths):
        if paths and all(p.is_file() for p in paths):
            stamps.append((name,max(p.stat().st_mtime_ns for p in paths)))
    def rank(base, name):
        return [base/f'rank-{i}'/(name+'.json') for i in range(8)]
    if not sequence:
        add('collective_ready',rank(hot,'COLLECTIVE-READY'))
        add('load_intent',rank(hot,'LOAD-INTENT'))
        add('worker_built',rank(hot,'WORKER-BUILT'))
        add('resident_ready',[exchange/'READY.json'])
    rollout={}
    if local and sequence==0 and cfg['generation'].get('closed_first_window'):
        source=cfg['generation']['closed_first_window']; sealed=read(Path(source['inventory']['path']))
        if cmd and cmd['generation_inventory_ref']!=source['inventory']:
            raise ValueError('consumed a different recovery window')
        rollout=dict(recovered_inventory_sha256=source['inventory']['sha256'],
                     recovered_recordings=len(read(Path(sealed['files']['SELECTED.json']['path']))['draws']))
    elif local:
        cohort=hot/'windows'/f'{sequence:06d}'/'cohort'
        plan=read(cohort/'SELECTED.json')
        reservation=cohort/'RESIDENT-GENERATION-INTENT.json'
        if reservation.exists():
            import hashlib
            intent=read(reservation)
            if (intent['owner']['run_id']!=owner['run_id'] or intent['owner']['sequence']!=sequence or
                    intent['window']['sha256']!=hashlib.sha256((cohort/'SELECTED.json').read_bytes()).hexdigest()):
                raise ValueError('rollout intent belongs to a different window')
            add('rollout_intent',[reservation])
        generated=[cohort/'groups'/str(d['draw_index'])/'GENERATED.json' for d in plan['draws']]
        present=[p for p in generated if p.is_file()]
        if present:
            add('first_group',[min(present,key=lambda p:p.stat().st_mtime_ns)])
        add('all_generated',generated)
        add('rollout_closed',[cohort/'GENERATION-INVENTORY.json'])
        rollout=dict(generated_recordings=len(present),planned_recordings=len(generated))
        if with_decode_waves and reservation.is_file():
            width=cfg['generation'].get('rollout_prompts_per_rank',1)
            if width==1:
                rollout['completed_full_waves'] = decode_waves(
                    generated, reservation, len(owner['objects']), cfg['generation']['episodes_per_recording'])
            else:
                # Individual GENERATED timestamps within the same macro describe
                # serial receipt publication, not separate model decode waves.
                ranks=len(owner['objects'])
                local=(len(generated)+ranks-1)//ranks if width=='macro' else width
                wave_size=ranks*local
                rollout.update(prompts_per_rank=local,decode_width_mode='active_row_compaction',
                    scheduled_waves=(len(generated)+wave_size-1)//wave_size)
    add('command',[command_path])
    folder=root/cfg['generation']['runtime']['cohort_dir']
    batch=list(folder.glob('REFERENCE-BATCH-*.json'))
    if len(batch)>1:raise ValueError('ambiguous reference roster')
    add('reference_ready',batch)
    selected=folder/'SELECTED.json'
    if selected.is_file():
        groups=[folder/'groups'/str(row['draw_index'])/'GROUP.json' for row in read(selected)['draws']]
        add('all_groups',groups)
    add('consumer_published',[folder/'COMPLETE.json'])
    for event,marker in [('finalized','FINALIZE-RESULT'),('accepted','ACCEPTED-COHORT'),
                         ('update_intent','UPDATE-INTENT'),('backwards','BACKWARDS'),
                         ('loss','LOSS'),('rank_result','RESULT')]:
        add(event,rank(root,marker))
    add('command_closed',[root/'CLOSED.json'])
    timings={}
    for (a,x),(b,y) in zip(stamps,stamps[1:]):
        if y<x:raise ValueError('actor receipt times reversed: '+a+' -> '+b)
        timings[a+'_to_'+b]=(y-x)/1e9
    extra={}
    if (folder/'COMPLETE.json').is_file():
        complete=read(folder/'COMPLETE.json');files=read(folder/'FILES.json')
        if files.get('layout')=='group_refs_v1':
            import hashlib
            def local_member(path,ref):
                raw=path.read_bytes()
                if ref['path']!=str(path) or ref['bytes']!=len(raw) or hashlib.sha256(raw).hexdigest()!=ref['sha256']:
                    raise ValueError('consumer member differs: '+path.name)
                return json.loads(raw)
            files=local_member(folder/'FILES.json',complete['files_ref'])
            online=local_member(folder/'online.json',files['refs']['online'])
            if online['schema']!='group-online-index-v1' or not complete['training_ready']:
                raise ValueError('unaccepted indexed consumer')
            extra=dict(layout=files['layout'],online_bytes=files['refs']['online']['bytes'],
                       indexed_groups=len(online['groups']),published_episodes=complete['complete_episodes'])
    return dict(**extra,**rollout,metric='single_actor_host_marker_intervals',run=owner['run_id'],sequence=sequence,
                generation_sha256=cmd['generation_inventory_ref']['sha256'] if cmd else None,ranks=len(owner['objects']),
                latest=stamps[-1][0] if stamps else None,intervals_s=timings,stamps_ns=dict(stamps),
                reference=read(batch[0]) if batch else None)

if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--hot',type=Path,required=True);p.add_argument('--sequence',type=int,required=True)
    p.add_argument('--decode-waves', action='store_true', help='read token counts for full resident rollout waves')
    a=p.parse_args();print(json.dumps(observe(a.hot,a.sequence,with_decode_waves=a.decode_waves),indent=2))
