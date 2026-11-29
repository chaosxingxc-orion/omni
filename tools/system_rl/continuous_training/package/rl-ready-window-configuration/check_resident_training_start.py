"""Read-only startup audit. Pending, failed and accepted are distinct states."""
import argparse
import hashlib
import json
import math
from pathlib import Path


def demand(condition, message):
    if not condition:
        raise ValueError(message)


def data(path):
    return json.loads(path.read_bytes())


def pinned(ref, path):
    raw=path.read_bytes()
    demand(str(path)==ref['path'] and len(raw)==ref['bytes'] and
           hashlib.sha256(raw).hexdigest()==ref['sha256'], 'receipt differs: '+str(path))
    return json.loads(raw)


def wait_for_start(bundle,steps,period):
    """Watch only the pending boundary and terminal receipt, with a periodic fallback."""
    import ctypes,os,select
    demand(period>0,'positive fallback interval required')
    lib=ctypes.CDLL(None,use_errno=True)
    while True:
        result=audit(bundle,steps)
        if result['passed'] or result['exit_code'] is not None:return result
        stage,name=result['waiting_for'].rsplit(' ',1)
        h=bundle/'hot';cohort=h/'windows'/name/'cohort'
        target={'resident ready':h/'resident'/'READY.json',
                'rollout intent':cohort/'RESIDENT-GENERATION-INTENT.json',
                'closed command':h/'resident/results'/name/'CLOSED.json',
                'first generated recording':cohort/'groups'}[stage]
        folder=target if stage=='first generated recording' else target.parent
        while not folder.is_dir():folder=folder.parent
        fd=lib.inotify_init1(os.O_CLOEXEC)
        if fd<0:raise OSError(ctypes.get_errno(),'inotify_init1')
        try:
            for directory in ({h,folder} if h.is_dir() else {folder}):
                if lib.inotify_add_watch(fd,bytes(directory),0x80|0x100)<0:
                    raise OSError(ctypes.get_errno(),'inotify_add_watch')
            if stage=='first generated recording' and folder==target:
                for group in folder.iterdir():
                    if group.is_dir() and lib.inotify_add_watch(fd,bytes(group),0x80|0x100)<0:
                        raise OSError(ctypes.get_errno(),'watch recording')
            # Close the setup race; monotonic closed receipts cannot disappear.
            if (h/'EXIT.json').exists() or (target.is_file() if stage!='first generated recording'
                    else any(target.glob('*/GENERATED.json'))):continue
            select.select([fd],[],[],period)
        finally:os.close(fd)


def audit(bundle, steps):
    demand(steps>0,'positive number of startup updates required')
    cfg=data(bundle/'TRAIN.local.json');h=bundle/'hot';ex=h/'resident'
    demand(cfg['generation']['rollout_backend']=='resident_hf' and Path(cfg['hot'])==h,'wrong actor or hot root')
    if not (ex/'READY.json').is_file():
        exitfile=h/'EXIT.json'
        return dict(run=cfg['name'],passed=False,waiting_for='resident ready 000000',updates=[],
                    exit_code=data(exitfile)['exit_code'] if exitfile.exists() else None)
    owner=data(ex/'OWNER.json');ready=data(ex/'READY.json')
    pinned(ready['owner_ref'],ex/'OWNER.json')
    peers=owner['objects'];run=cfg['continuous_actor']['run_id']
    demand(owner['run_id']==run==ready['run_id'] and owner['boot_id']==cfg['boot_id'] and
           len(peers)==len(cfg['devices'])==len({p[0] for p in peers}),'wrong resident owner')
    head=ready['checkpoint_sha256'];version=cfg['initial_actor']['version'];prev=ex/'READY.json';results=[]
    def pending(stage):
        exit_path=h/'EXIT.json'
        return dict(run=run,passed=False,waiting_for=stage,updates=results,
                    exit_code=data(exit_path)['exit_code'] if exit_path.exists() else None)
    for seq in range(steps+1):
        name=f'{seq:06d}';root=ex/'results'/name
        replay=cfg['generation'].get('closed_first_window') if seq==0 else None
        cohort=Path(replay['window'])/'cohort' if replay else h/'windows'/name/'cohort'
        origin=cohort/'RESIDENT-GENERATION-INTENT.json'
        if not origin.is_file():return pending('rollout intent '+name)
        o=data(origin)['owner']
        demand(o['backend']=='resident_hf' and o['checkpoint_sha256']==head and o['policy_version']==version
               and o['step']==seq and o['sequence']==seq and o['boot_id']==owner['boot_id'] and
               (replay or o['run_id']==run),'rollout not bound to preceding live policy')
        if seq==steps:
            path=next((cohort/'groups').glob('*/GENERATED.json'),None)
            if path is None:return pending('first generated recording '+name)
            group=data(path);episodes=group['episodes']
            demand(len(episodes)==cfg['generation']['episodes_per_recording'] and all(
                not e['synthetic'] and len(e['calls'])==1 for e in episodes),'invalid continuation group')
            expected=dict(o,query_draw_id=group['query_draw_id'])
            for e in episodes:
                call=e['calls'][0];env=call['envelope']
                demand(env['actor']==expected and env['request_id']==call['packet']['request_id'] and
                       call['token_ids'] and len(call['token_ids'])==len(call['behavior_logprobs']),
                       'continued actions have no live policy binding')
                for key,digest_key in (('token_ids','token_sha256'),('behavior_logprobs','behavior_logprobs_sha256')):
                    raw=json.dumps(call[key],sort_keys=True,separators=(',',':'),allow_nan=False).encode()
                    demand(hashlib.sha256(raw).hexdigest()==env[digest_key],'continued action payload changed')
            return dict(run=run,passed=True,updates=results,continued_sequence=seq,continued_policy=version,
                        continued_group=group['group_id'],continued_group_sha256=hashlib.sha256(path.read_bytes()).hexdigest())
        closed=root/'CLOSED.json'
        if not closed.is_file():return pending('closed command '+name)
        cl=data(closed);res=pinned(cl['result_ref'],root/'RESULT.json');intent=data(root/'COMMAND-INTENT.json')
        cmd=intent['command'];inventory=cmd['generation_inventory_ref']
        if replay:demand(inventory==replay['inventory'],'wrong recovered inventory')
        pinned(inventory,cohort/'GENERATION-INVENTORY.json')
        demand(cl['immutable'] and cl['run_id']==run and cl['sequence']==seq and cmd['run_id']==run and
               cmd['sequence']==seq and cmd['checkpoint_sha256']==head and cl['source_boot']==owner['boot_id'] and
               cmd['previous_close_sha256']==hashlib.sha256(prev.read_bytes()).hexdigest(),'broken command chain')
        demand(res['status']=='updated' and res['optimizer_steps']==1,'window did not update')
        ck=pinned(res['checkpoint_ref'],root/f'step-{seq+1}'/'COMMITTED.json')
        ob=res['result']['objective_observation'];clock=res['clock']
        demand(ck['recoverable'] and ck['clock']==clock and ck['step']==seq+1==clock['successful_optimizer_steps'] and
               math.isfinite(ob['gradient_norm']) and ob['gradient_norm']>0 and
               all(math.isfinite(x) for x in ob['components'].values()),'invalid committed update')
        demand(len(cl['rank_live_refs'])==len(peers),'missing live rank receipt')
        for rank,peer in enumerate(peers):
            d=root/f'rank-{rank}';live=pinned(cl['rank_live_refs'][rank],d/'LIVE.json')
            loss=data(d/'LOSS.json');rr=pinned(live['result_ref'],d/'RESULT.json')
            demand(loss['rank']==live['rank']==rr['rank']==rank and live['objects']==peer and
                   loss['step']==rr['step']==seq+1,'loss, worker or optimizer changed')
        version='checkpoint-sha256:'+ck['ranks'][0]['files']['lora_adapter/adapter_model.safetensors']
        head=res['checkpoint_ref']['sha256'];prev=closed
        results.append(dict(step=seq+1,checkpoint=head,recordings=len(res['group_ids']),
                            episodes=ob['global_episode_denominator'],actions=ob['action_tokens'],
                            components=ob['components'],gradient_norm=ob['gradient_norm']))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('bundle',type=Path)
    parser.add_argument('--steps',type=int,required=True)
    parser.add_argument('--wait-seconds',type=int,help='wait for filesystem events, with this fallback interval')
    parser.add_argument('--receipt',type=Path,help='write a verified startup receipt on success')
    args=parser.parse_args();bundle=args.bundle.resolve()
    result=(audit(bundle,args.steps) if args.wait_seconds is None else wait_for_start(bundle,args.steps,args.wait_seconds))
    if args.receipt and result['passed']:
        import os,tempfile
        raw=(json.dumps(result,indent=2,allow_nan=False)+'\n').encode()
        with tempfile.NamedTemporaryFile(dir=args.receipt.parent) as tmp:
            tmp.write(raw);tmp.flush();os.fsync(tmp.fileno())
            try:os.link(tmp.name,args.receipt)
            except FileExistsError:demand(args.receipt.read_bytes()==raw,'startup receipt already differs')
        fd=os.open(args.receipt.parent,os.O_DIRECTORY)
        try:os.fsync(fd)
        finally:os.close(fd)
    print(json.dumps(result,allow_nan=False))
    raise SystemExit(0 if result['passed'] else 75 if result['exit_code'] is None else 1)
