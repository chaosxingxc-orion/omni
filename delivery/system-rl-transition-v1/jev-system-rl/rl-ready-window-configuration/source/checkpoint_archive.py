"""Configure existing closed-return stream + accepted independent client commits.

No source snapshot, source unlink, new tar writer, or new recovery implementation.
The accepted client's exact primitives are loaded by AST without its running loop.
"""
import ast
import hashlib
import json
import os
import pathlib
import sys
import time
import uuid
from pathlib import Path
from dependencies import require,sha,HERE,JEV
from run_package import pin,read,write


def finite_runtime_paths():
    candidates=(HERE.parent/'offline-policy-design',HERE.parents[1]/'offline-policy-design')
    flow_dir=next((path for path in candidates if (path/'package_flow.py').is_file()),None)
    require(flow_dir is not None,'finite package runtime is missing from the archive release')
    for path in (flow_dir,JEV/'src'):
        if str(path) not in sys.path:sys.path.insert(0,str(path))


def trigger(config,directory,plan):
    """Configured detached CPU archive; same script resumes same sealed task."""
    spec=config['archive'];directory=Path(directory)
    # Archive new data, actual diagnostic evidence and full recovery commits.
    # The existing SHA object store reuses unchanged checkpoint objects.
    # Policy-only responses without new evidence still avoid duplicate work.
    returned=read(directory/'returned/RETURN.json')
    has_data=bool(returned.get('trajectory_ref'))
    has_diagnostic=any(returned.get(k) for k in ('raw_ref','rollout_logits_index_ref','generation_inventory_ref'))
    full=returned.get('full_checkpoint') is True
    ref=returned.get('checkpoint_ref')
    if ref is not None:full=full or read(ref).get('kind')!='resident_policy_only'
    if not (has_data or has_diagnostic or full or returned.get('ended')):return dict(status='NO_NEW_SEALED_DATA_OR_FULL_CHECKPOINT',source_removed=False)
    if not spec.get('async',False):return archive_transport(config,directory,plan)
    from storage import environment
    state=directory/'archive-dispatch';environment(state,0)
    config_ref=write(state/'CONFIG.json',config);plan_ref=write(state/'TRANSPORT.json',plan)
    if (state/'LAUNCH-INTENT.json').exists():
        # The child owns archive.guard and a durable COMPLETE. Observe only;
        # timeout/disconnect is never authority to replace an unknown child.
        return dict(status='original_archive_intent_retained',config_ref=config_ref,transport_ref=plan_ref)
    argv=[__import__('sys').executable,'-B',str(HERE/'checkpoint_archive.py'),'--config',config_ref['path'],
          '--transport',str(state),'--state-directory',str(directory)]
    write(state/'LAUNCH-INTENT.json',dict(argv=argv,automatic_retry=False))
    with (state/'worker.log').open('ab') as log:
        child=__import__('subprocess').Popen(argv,stdout=log,stderr=log,start_new_session=True)
    return write(state/'LAUNCHED.json',dict(pid=child.pid,source_boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
        start_ticks=int(Path('/proc',str(child.pid),'stat').read_text().rsplit(')',1)[1].split()[19]),config_ref=config_ref,transport_ref=plan_ref))


def primitives(spec,receipt_root):
    cleanup=pin(spec['client_source_ref']);original=pin(spec['primitives_source_ref'])
    acceptance=pin(spec['acceptance_ref'])
    # Load only reviewed definitions; importing archive_cleanup would take its
    # active worker's config/guard and must never happen.
    namespace=dict(os=os,pathlib=pathlib,P=Path,uuid=uuid,json=json,time=time,hashlib=hashlib,__builtins__=__builtins__)
    for ref,names in ((original,{'syncdir','mkdir','commitfile','replace','digest'}),
                      (cleanup,{'encode','save','sha','acceptable_client'})):
        tree=ast.parse(Path(ref['path']).read_text())
        nodes=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names]
        require({n.name for n in nodes}==names,'accepted client interface changed')
        exec(compile(ast.Module(body=nodes,type_ignores=[]),ref['path'],'exec'),namespace)
    namespace.update(B=Path(receipt_root),OLD=Path(acceptance['path']).parent,
        ENGINE=Path(cleanup['path']).parent.parent/'npu181-local-cleanup-v1/apply_remote.py')
    require(Path(original['path']).parent==namespace['OLD'],'client primitive provenance differs')
    namespace['mkdir'](Path(receipt_root))
    namespace['acceptable_client']() # kernel/srcversion/boot/file+parent fsync evidence, same original checks
    return namespace


def current_boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def install_object(source,target,row,h,*,room,digest,syncdir):
    """A failed space or integrity check preserves the source and publishes nothing."""
    size=row['bytes']
    require(source.stat().st_size==size,'archive source object size changed')
    if target.exists():
        require(target.stat().st_size==size and digest(target)==h,'permanent object collision; preserve source')
        return False
    pending=target.with_name(h+'.incoming-'+uuid.uuid4().hex)
    created=False
    try:
        room(target.parent,size)
        with source.open('rb') as stream,pending.open('xb') as output:
            created=True
            count=0
            while chunk:=stream.read(8<<20):
                count+=len(chunk)
                require(count<=size,'archive source grew during transfer')
                output.write(chunk)
            output.flush();os.fsync(output.fileno())
        require(count==size and digest(pending)==h,'archive object transfer/readback drift')
        room(target.parent,0)
        # Both names refer to the already verified and synced inode on success.
        try:os.link(pending,target)
        except FileExistsError:
            require(target.stat().st_size==size and digest(target)==h,'permanent concurrent object collision')
            return False
        return True
    finally:
        if created:
            pending.unlink()
            syncdir(target.parent)


def retire_finite_queue(config,plan,graph,complete_ref,objects,*,read_ref=read):
    """Run only after the existing archive client committed and verified the full backup."""
    import fcntl
    from package_flow import Flow
    spec=config['archive'];q=spec['finite_queue'];task=plan['job']['task']['finite_boundary']
    flow=Flow(read_ref(q['generation_ref']))
    check_root=Path(spec['root'])/'archives/finite-packages'
    require(flow.g['run']==task['run']==config['run_id'] and spec['full_checkpoint'] is True
            and flow.g.get('queue_retention')=='after_archived_checkpoint'
            and check_root.is_dir() and check_root==check_root.resolve(),'unbound finite queue retention')
    from stream_cursor import StreamCursor
    from finite_groups import identity
    returned=graph['files']['RETURN.json']
    require(returned['sha256']==graph['closure']['return_sha256'],'wrong finite archive return')
    def from_archive(ref):
        require(ref in graph['files'].values() and graph['objects'][ref['sha256']]['bytes']==ref['bytes'],
                'checkpoint metadata is not part of this archive')
        # The archiver has already verified all of these objects.
        return read_ref(dict(ref,path=str(objects/'objects'/ref['sha256'])))
    ret=from_archive(returned);ck=from_archive(ret['checkpoint_ref']);clock=ck['clock']
    closed_ref=next(ref for ref in graph['files'].values() if ref['path']==graph['closure']['closed_path'])
    closed=from_archive(closed_ref)
    settings=read_ref(q['settings_ref'])
    cursor=StreamCursor(flow,settings,tail=q['tail'],clock=clock)
    sequence=task['sequence']
    require(ret['schema']=='finite-package-return-v1' and ret['full_checkpoint'] is True
            and ret['generation']==clock['generation']==flow.key and ret['clock']==clock
            and ck['contract']['generation']==flow.key and ck['contract']['purpose']=='fresh_generation'
            and ck['kind']==ck['storage_mode']=='lora_training_state' and ck['recoverable'] is True
            and ck['step']==clock['successful_optimizer_steps']>0
            and clock['through']>=0 and sequence==cursor.first+clock['through']
            and closed['schema']=='formal-resident-command-v1' and closed['immutable'] is True
            and closed['run_id']==task['run'] and closed['source_boot']==plan['job']['source_boot']
            and closed['sequence']==sequence and closed['clock']==clock
            and closed['return_ref']==returned and closed['checkpoint']==ret['checkpoint_ref']
            and closed['contract']==identity(ck['contract']),
            'archive does not cover this exact finite queue checkpoint')
    checkpoint_path=Path(ret['checkpoint_ref']['path'])
    members={ref['path']:ref for ref in graph['files'].values()}
    ranks=ck['ranks'];world=flow.g['actor_geometry']['world']
    require(checkpoint_path==Path(closed_ref['path']).parent/f"step-{ck['step']}"/'COMMITTED.json'
            and {'scheduler','training_lineage','source_identity','base_identity'}<=ck.keys()
            and ck['world_size']==world==8 and [row['rank'] for row in ranks]==list(range(world)),
            'archive lacks the exact recovery metadata')
    require({'lora_adapter/adapter_model.safetensors','lora_adapter/adapter_config.json'}<=ranks[0]['files'].keys()
            and all({f'jev-master-rank-{rank}.pt',f'replay-rng-rank-{rank}.pt'}<=row['files'].keys()
                    for rank,row in enumerate(ranks)), 'archive lacks the optimizer, RNG or adapter state')
    for row in ranks:
        for name,digest in row['files'].items():
            member=Path(name)
            require(not member.is_absolute() and '..' not in member.parts and
                    members.get(str(checkpoint_path.parent/member),{}).get('sha256')==digest,
                    'archive lacks a checkpoint shard')
    lock_path=Path(q['guard'])
    from storage import storage
    storage.check_paths({'finite_queue_guard':lock_path.parent},min_free_fraction=0.0)
    require(lock_path==lock_path.resolve() and lock_path.is_file(),'finite queue cleanup guard is absent')
    with lock_path.open('rb') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX)
        return flow.retire_prefix(check_root,clock,complete_ref)


def archive_transport(config,directory,plan):
    """Original accepted independent client, one permanent full object per hash.

    A task graph commits last. Neither a local cache nor successful source close
    constitutes permanent custody. Never removes authoritative source assets.
    """
    from checkpoint_inventory import validate_manifest,object_path,digest
    from transport import pull_stream,unpack_closed,restore_locations
    spec=config['archive'];directory=Path(directory);state=directory/'archive'
    queue=spec.get('finite_queue')
    if queue is not None:
        finite_runtime_paths()
        require('finite_boundary' in plan['job']['task'] and
                type(queue.get('archive_min_free_bytes')) is int and queue['archive_min_free_bytes']>0,
                'finite queue requires a configured absolute archive reserve')
    permanent=Path(spec['root']);run_id=config['run_id']
    require(permanent.is_absolute(),'explicit permanent archive root required')
    require(run_id and Path(run_id).name==run_id and run_id not in ('.','..'),'archive run identifier')
    require(plan['host'] in ('npu2','npu'),'archive source host boundary')
    source_boot=plan['job']['source_boot'];boot=current_boot()
    require(boot!=source_boot,'affected source cannot act as archive client')
    from storage import environment,configure_scope
    if config.get('client_storage_bytes'):
        configure_scope(config['output_root'],config['client_storage_bytes'],run_id+':client',current_boot(),noncheckpoint_limit_bytes=config.get('client_noncheckpoint_limit_bytes'))
    environment(state,spec['local_staging_bytes'])
    import fcntl
    with (state/'archive.guard').open('ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        def room(path,incoming):
            if queue is not None:
                from package_flow import archive_headroom
                return archive_headroom(path,incoming,min_free_bytes=queue['archive_min_free_bytes'])
            st=os.statvfs(path)
            require(st.f_blocks>0 and st.f_files>0 and st.f_favail>=0 and st.f_favail/st.f_files>=.05
                    and st.f_bavail*st.f_frsize>=max(20*1024**3,.1*st.f_blocks*st.f_frsize)+incoming,
                    'permanent archive reserve insufficient or inode availability unknown; keep source')
        room(permanent,0)
        p=primitives(spec,state) # accepted independent client boot/kernel/fsync
        require(Path(plan['task_identity']).name==plan['task_identity'] and plan['task_identity'] not in ('.','..'),'archive task identifier')
        dest=permanent/'archives'/run_id/plan['task_identity'];p['mkdir'](dest)
        objects=permanent/'archives'/'checkpoint-inventory';p['mkdir'](objects/'objects')
        completed=dest/'COMPLETE.json'
        value=dict(task_identity=plan['task_identity'],source_boot=source_boot,run_id=run_id,
            source_target=plan['target'],source_commit='source-pins:'+sha(HERE/'SOURCE-PINS.json'),
            full_checkpoint=spec['full_checkpoint'],client_source_ref=spec['client_source_ref'],acceptance_ref=spec['acceptance_ref'])
        if queue is not None:value['finite_queue']=queue
        def finish(graph):
            complete_ref=pin(completed)
            write(state/'ARCHIVE-VERIFIED.json',dict(complete_ref=complete_ref,source_removed=False))
            if queue is not None and not queue.get('retain_payload', False):
                marker=state/'QUEUE-RETIRED.json'
                if not marker.exists():
                    reclaimed=retire_finite_queue(config,plan,graph,complete_ref,objects)
                    write(marker,dict(complete_ref=complete_ref,reclaimed_bytes=reclaimed))
                require(read(marker)['complete_ref']==complete_ref,'retirement receipt refers to a different checkpoint')
            return complete_ref
        write(state/'ARCHIVE-INTENT.json',value)
        if completed.exists():
            record=read(completed);require(record['intent']==value,'archive completed identity differs')
            require(digest(dest/'CLOSED-MANIFEST.json')==record['graph_sha256'],'completed graph changed')
            manifest=json.loads((dest/'CLOSED-MANIFEST.json').read_text());validate_manifest(manifest)
            for h,row in manifest['objects'].items():
                target=object_path(objects,h)
                require(target.is_file() and target.stat().st_size==row['bytes'] and digest(target)==h,'permanent object lost/corrupt; keep source')
            return finish(manifest)
        verified=directory/'returned'
        if not (verified/'WIRE-MANIFEST.json').is_file():
            cache=spec.get('checkpoint_cache_root',config.get('checkpoint_cache_root',str(Path(config['output_root'])/'checkpoint-inventory')))
            write(state/'REQUEST.json',dict(run=dict(host=plan['host'],source_boot=source_boot,checkpoint_cache_root=cache)))
            archive=state/'closed-return.tar'
            if not archive.exists():
                task=plan['job']['task']
                if 'finite_boundary' in task:
                    q=task['finite_boundary'];target=Path(plan['target']);seq=q['sequence']
                    require(target.is_absolute() and target==target.resolve() and type(seq) is int and seq>=0 and
                            q['run']==run_id and spec['full_checkpoint'] is True,'invalid finite archive boundary')
                    write(state/'RESIDENT-CALL.json',dict(sequence=seq,target=str(target)))
                    if queue is not None and queue.get('retain_payload', False):
                        # Bounded runs may have no deployed queue reader. Use
                        # this archive release's same closed-result reader.
                        reader = ['-c', (HERE/'pull_closed.py').read_text()]
                    else:
                        reader = [str(target/'pull_closed.py')]
                    args=['python3','-B',*reader,str(target/'hot/resident/results'/f'{seq:06d}'),
                          str(spec['max_bytes']),'--formal-resident','--owner='+run_id]
                else:
                    code=(HERE/'pull_closed.py').read_text()
                    args=['python3','-B','-c',code,plan['target'],str(spec['max_bytes'])]
                    if task.get('resident',{}).get('enabled') and not task.get('_resident_attach'):
                        args+=['--resident-command','--command-root='+str(Path(plan['target'])/'control/package/hot/resident/results/000000')]
                if spec['full_checkpoint']:args+=['--full-checkpoint']
                result=pull_stream(state,args,lock.fileno(),time.time()+spec['timeout_seconds'])
                require(result.returncode==0,'archive pull incomplete; retain all authoritative source state')
            unpack_closed(archive,state/'verified');verified=state/'verified'
        restore_locations(verified)
        manifest=read(verified/'WIRE-MANIFEST.json');validate_manifest(manifest)
        require(manifest['closure']['source_boot']==source_boot,'archive closure source boot drift')
        if queue is not None:
            seq=plan['job']['task']['finite_boundary']['sequence']
            expected=Path(plan['target'])/'hot/resident/results'/f'{seq:06d}'/'CLOSED.json'
            require(manifest['closure']['closed_path']==str(expected),'finite archive target or boundary differs')
        logical=read(verified/'LOCATION-MAP.json')
        by_hash={ref['sha256']:Path(logical[ref['path']]) for ref in manifest['files'].values()}
        copied=0;reused=0
        # A previously complete immutable object can be shared across every
        # diagnostic/finalize and A1/A2/B2 graph. Full content is verified again.
        for h,row in sorted(manifest['objects'].items()):
            source=by_hash[h];target=object_path(objects,h)
            if install_object(source,target,row,h,room=room,digest=digest,syncdir=p['syncdir']):
                copied+=row['bytes']
            else:reused+=row['bytes']
        graph=dict(manifest)
        graph['objects']={h:dict(row,member=None) for h,row in manifest['objects'].items()}
        graph_path=dest/'CLOSED-MANIFEST.json';encoded=p['encode'](graph)
        if graph_path.exists():require(json.loads(graph_path.read_text())==graph,'permanent graph collision')
        else:p['commitfile'](graph_path,encoded)
        record=dict(schema='permanent-closed-cas-v1',intent=value,graph_sha256=digest(graph_path),object_root=str(objects),
            files=len(graph['files']),unique_objects=len(graph['objects']),new_object_bytes=copied,reused_object_bytes=reused,
            watermark=manifest['closure']['return_sha256'],client_boot=boot,source_authority_preserved=True,source_removed=False,
            independent_file_and_parent_fsync=True,local_cache_is_permanent_backup=False)
        p['commitfile'](completed,p['encode'](record))
        return finish(graph)


def bind_finite_queue(config,experiment,generation_ref):
    from package_flow import Flow
    roles=experiment['roles'];flow=Flow(read(generation_ref))
    require(experiment['schema']=='finite-experiment-v1' and
            flow.g['run']==experiment['producer_plan']['run']==config['run_id'] and
            Path(roles['archive']['archive_root'])==Path(config['archive']['root'])/'archives/finite-packages',
            'checkpoint archive and finite experiment differ')
    config=dict(config,archive=dict(config['archive']))
    queue = dict(generation_ref=generation_ref, settings_ref=roles['settings_ref'],
                 tail=experiment['consumer']['tail'], archive_min_free_bytes=roles['archive_min_free_bytes'])
    if flow.g.get('queue_retention') == 'after_archived_checkpoint':
        queue['guard'] = roles['archive']['retention_guard']
    else:
        queue['retain_payload'] = True
    config['archive']['finite_queue'] = queue
    return config,flow


def watch_finite(experiment,provenance,directory):
    """Pull only configured boundaries from the original resident owner."""
    import fcntl
    import re
    import shlex
    import subprocess
    from finite_closed_pull import ensure_registration, registered_settings
    from package_flow import archive_headroom
    from package_roles import require_local
    from stream_cursor import StreamCursor
    roles=experiment['roles'];archive=roles['archive'];checkpoint=archive['checkpoint']
    client=read(archive['client_ref']);destination=Path(archive['archive_root'])
    require(destination==Path(client['root'])/'archives/finite-packages' and destination==destination.resolve(),
            'wrong finite archive destination')
    archive_headroom(destination if destination.is_dir() else destination.parent,
                      archive['archive_workload_bytes'],min_free_bytes=roles['archive_min_free_bytes'])
    require(archive['boot_id']==current_boot(),'finite watcher is not on the configured archive client')
    hot=Path(archive['hot'])
    require_local(hot,archive['budget_bytes'])
    require(directory==directory.resolve() and directory!=hot and directory.is_relative_to(hot),
            'checkpoint watcher must use the admitted local archive directory')
    root=Path(roles['registration_root'])
    ensure_registration(experiment,provenance,root)
    from finite_groups import identity
    generation_ref=pin(root/'GENERATION.json');registered=read(root/'REGISTERED.json')
    require(registered['plan']==identity(experiment['producer_plan']) and
            registered['generation']==identity(read(generation_ref)) and registered['provenance']==provenance,
            'checkpoint watcher generation must match the original registration')
    from dependencies import local_path, register_locations
    settings = roles['settings_ref']
    if 'closed_pull' in archive and not local_path(settings['path']).is_file():
        register_locations({settings['path']: str(registered_settings(experiment, root))})
    deployment=experiment['consumer']['deployment'];initial=Path(deployment['bundle'])
    source_boot=deployment['boot_id'];run_id=experiment['producer_plan']['run']
    host=checkpoint['host']
    require(host=='npu' and source_boot!=current_boot() and initial.is_absolute() and '..' not in initial.parts
            and re.fullmatch(r'[a-z0-9][a-z0-9.-]+',initial.name),'wrong checkpoint owner binding')
    config=dict(run_id=run_id,output_root=str(directory),
                archive=dict(client,full_checkpoint=True,local_staging_bytes=checkpoint['local_staging_bytes'],
                             max_bytes=checkpoint['max_bytes'],timeout_seconds=checkpoint['timeout_seconds'],
                             checkpoint_cache_root=str(directory/'inventory')))
    config,flow=bind_finite_queue(config,experiment,generation_ref)
    cursor=StreamCursor(flow,read(roles['settings_ref']),tail=experiment['consumer']['tail'])
    owner_registration_ref=generation_ref
    owner_generation=flow.g['generation']
    if owner_generation>0:
        ownership=checkpoint.get('initial_owner')
        require(isinstance(ownership,dict) and set(ownership)=={'bundle','generation_ref'},
                'successor checkpoint watcher requires the original consumer claim')
        initial=Path(ownership['bundle'])
        owner_registration_ref=ownership['generation_ref']
        original=read(owner_registration_ref)
        require(original['generation']==0 and all(original[k]==flow.g[k] for k in ('run','stream'))
                and initial.is_absolute() and initial==initial.resolve() and '..' not in initial.parts
                and re.fullmatch(r'[a-z0-9][a-z0-9.-]+',initial.name),
                'successor checkpoint watcher changed the original consumer lineage')
        owner_generation=0
    queue = config['archive']['finite_queue']
    if not queue.get('retain_payload', False):
        guard=Path(queue['guard'])
        require(guard==guard.resolve() and guard.is_file() and guard.is_relative_to(hot)
                and guard!=Path(archive['guard']),'retention requires its own provisioned local guard')
    deadline=archive['deadline_epoch'];poll=checkpoint['poll_seconds']
    require(poll>0 and checkpoint['timeout_seconds']>0 and deadline>time.time(),'invalid checkpoint watcher lifetime')
    remote=(HERE/'pull_closed.py').read_text()
    series=identity([run_id,flow.g['stream'],owner_generation])
    directory.mkdir(exist_ok=True)
    with (directory/'watch.guard').open('ab') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        for ordinal in range(cursor.size):
            if (ordinal+1)%cursor.every and ordinal+1!=cursor.size:continue
            sequence=cursor.first+ordinal
            name=f'finite-{sequence:06d}';state=directory/name
            marker_name='ARCHIVE-VERIFIED.json' if queue.get('retain_payload', False) else 'QUEUE-RETIRED.json'
            marker=state/'archive'/marker_name
            complete=Path(client['root'])/'archives'/run_id/name/'COMPLETE.json'
            if marker.is_file():
                previous=read(marker)
                require(previous['complete_ref']['path']==str(complete),
                        'prior finite archive verification points outside the configured boundary')
                intent=read(previous['complete_ref'])['intent']
                require(intent['run_id']==run_id and intent['task_identity']==name
                        and intent['source_boot']==source_boot and intent['finite_queue']==queue,
                        'prior finite archive verification belongs to a different boundary')
                continue
            saved=state/'archive/ARCHIVE-INTENT.json'
            previous=(read(complete)['intent'] if complete.is_file() else read(saved) if saved.is_file() else None)
            target=Path(previous['source_target']) if previous is not None else initial
            if previous is not None:
                require(previous['run_id']==run_id and previous['task_identity']==name
                        and previous['source_boot']==source_boot and previous['finite_queue']==queue,
                        'prior finite archive intent belongs to a different boundary')
            while not complete.is_file() and not (state/'archive/closed-return.tar').is_file():
                remaining=deadline-time.time()
                require(remaining>0,'checkpoint watcher deadline; keep queue and source')
                command=shlex.join(['python3','-B','-c',remote,'--finite-archive-boundary',str(initial),source_boot,
                                    owner_registration_ref['sha256'],flow.key,series,run_id,str(sequence)])
                status=json.loads(subprocess.check_output(['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=8',
                    host,command],timeout=min(remaining,checkpoint['timeout_seconds'])))
                if status['closed']:
                    resolved=Path(status['target'])
                    require(previous is None or resolved==target,'prior archive intent names another owner')
                    target=resolved
                    break
                require(not status['exited'],'resident stopped before the next checkpoint; keep queue and source')
                time.sleep(min(poll,max(0,deadline-time.time())))
            require(target.parent==initial.parent and re.fullmatch(r'[a-z0-9][a-z0-9.-]+',target.name),
                    'invalid resolved archive owner')
            require(previous is not None or not (state/'archive/closed-return.tar').exists(),
                    'staged checkpoint has no durable archive intent')
            plan=dict(task_identity=name,host=host,target=str(target),job=dict(source_boot=source_boot,
                task=dict(finite_boundary=dict(sequence=sequence,run=run_id))))
            archive_transport(config,state,plan)


def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--config');parser.add_argument('--transport');parser.add_argument('--state-directory')
    parser.add_argument('--finite-experiment');parser.add_argument('--site');parser.add_argument('--generation-ref')
    parser.add_argument('--watch-finite',action='store_true')
    args=parser.parse_args()
    if args.watch_finite:
        require(args.finite_experiment and args.site and args.state_directory and
                not (args.config or args.transport or args.generation_ref),'configure the finite watcher from one experiment')
        finite_runtime_paths()
        from multimodal_jev.local_config import load_config
        experiment,provenance=load_config(args.finite_experiment,args.site)
        watch_finite(experiment,provenance,Path(args.state_directory))
        return
    require(args.config and args.transport,'archive config and transport are required')
    config=read(args.config);directory=Path(args.state_directory or args.transport)
    from storage import commit
    try:
        if args.finite_experiment or args.site or args.generation_ref:
            require(args.finite_experiment and args.site and args.generation_ref,
                    'finite experiment, site and current generation must be bound together')
            finite_runtime_paths()
            from multimodal_jev.local_config import load_config
            experiment,_=load_config(args.finite_experiment,args.site)
            config,_=bind_finite_queue(config,experiment,pin(args.generation_ref))
        ref=archive_transport(config,directory,read(Path(args.transport)/'TRANSPORT.json'))
        commit(directory/'ARCHIVE-STATUS.json',dict(status='complete',complete_ref=ref,source_removed=False),replace=True)
    except Exception as error:
        commit(directory/'ARCHIVE-STATUS.json',dict(status='failed_preserve_authority',error=str(error),source_removed=False,
            resume_same_task=True),replace=True)
        raise

if __name__=='__main__':main()
