"""Configure existing closed-return stream + accepted independent client commits.

No source snapshot, source unlink, new tar writer, or new recovery implementation.
The accepted client's exact primitives are loaded by AST without its running loop.
"""
import ast
import hashlib
import json
import os
import pathlib
import time
import uuid
from pathlib import Path
from dependencies import require,sha,HERE
from run_package import pin,read,write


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


def archive_transport(config,directory,plan):
    """Original accepted independent client, one permanent full object per hash.

    A task graph commits last. Neither a local cache nor successful source close
    constitutes permanent custody. Never removes authoritative source assets.
    """
    from checkpoint_inventory import validate_manifest,object_path,digest
    from transport import pull_stream,unpack_closed,restore_locations
    spec=config['archive'];directory=Path(directory);state=directory/'archive'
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
        write(state/'ARCHIVE-INTENT.json',value)
        if completed.exists():
            record=read(completed);require(record['intent']==value,'archive completed identity differs')
            require(digest(dest/'CLOSED-MANIFEST.json')==record['graph_sha256'],'completed graph changed')
            manifest=json.loads((dest/'CLOSED-MANIFEST.json').read_text());validate_manifest(manifest)
            for h,row in manifest['objects'].items():
                target=object_path(objects,h)
                require(target.is_file() and target.stat().st_size==row['bytes'] and digest(target)==h,'permanent object lost/corrupt; keep source')
            write(state/'ARCHIVE-VERIFIED.json',dict(complete_ref=pin(completed),source_removed=False))
            return pin(completed)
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
                    args=['python3','-B',str(target/'pull_closed.py'),str(target/'hot/resident/results'/f'{seq:06d}'),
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
        write(state/'ARCHIVE-VERIFIED.json',dict(complete_ref=pin(completed),source_removed=False))
        return pin(completed)


def main():
    import argparse
    parser=argparse.ArgumentParser();parser.add_argument('--config',required=True);parser.add_argument('--transport',required=True);parser.add_argument('--state-directory')
    args=parser.parse_args();config=read(args.config)
    directory=Path(args.state_directory or args.transport)
    from storage import commit
    try:
        ref=archive_transport(config,directory,read(Path(args.transport)/'TRANSPORT.json'))
        commit(directory/'ARCHIVE-STATUS.json',dict(status='complete',complete_ref=ref,source_removed=False),replace=True)
    except Exception as error:
        commit(directory/'ARCHIVE-STATUS.json',dict(status='failed_preserve_authority',error=str(error),source_removed=False,
            resume_same_task=True),replace=True)
        raise

if __name__=='__main__':main()
