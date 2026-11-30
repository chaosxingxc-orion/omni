"""Exercise the unchanged resident archive reader on an intermediate and a final finite boundary."""
import hashlib
import importlib.util
import io
import json
import sys
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch
from finite_resident import close_shared_boundary
from finite_groups import identity
from package_flow import Flow,put,read
from stream_cursor import StreamCursor


def closed_stream_exit(root):
    member=dict(recording='fixture',group='fixture')
    slots=[[member]]
    flow=Flow(dict(run='fixture',stream='P',generation=0,anchor=identity('policy'),contract=identity('contract'),
                   validator='fixture',publisher='fixture',scope='P',slots=slots,fence='fixture',
                   roster_digest=identity(slots),environment_digest=identity('env'),upstream_vector_digest=identity('upstream')))
    hot=root/'source';archive=root/'test-archive'
    m=flow.seal(hot,0,[dict(member,node='P',anchor=flow.g['anchor'])],fence='fixture')
    obj=hot/'payload'/m['content']
    @contextmanager
    def failed_stream():
        with obj.open('rb') as f:yield f
        raise ValueError('transport terminal error')
    try:flow.archive(archive,0,m,failed_stream,admit_writer=lambda:None)
    except ValueError as error:assert str(error)=='transport terminal error'
    else:raise AssertionError('an unsuccessful source published archive state')
    assert obj.is_file() and not (archive/'payload'/m['content']).exists() and not flow.index(archive,'ready',0).exists()
    flow.archive(archive,0,m,lambda:obj.open('rb'),admit_writer=lambda:None)
    assert flow.index(archive,'ready',0).is_file()


def retired_prefix(root):
    slots=[[dict(recording=str(i),group=str(i))] for i in range(3)]
    flow=Flow(dict(run='retire-test',stream='P',generation=0,purpose='fresh_generation',
                   queue_retention='after_archived_checkpoint',anchor=identity('policy'),contract=identity('contract'),
                   validator='test',publisher='test',scope='P',slots=slots,fence='test',
                   roster_digest=identity(slots),environment_digest=identity('env'),upstream_vector_digest=identity('up')))
    hot=root/'producer';archive=root/'queue';inbox=root/'inbox'
    manifests=[]
    for n,(slot,) in enumerate(slots):
        m=flow.seal(hot,n,[dict(slot,node='P',anchor=flow.g['anchor'])],fence='test')
        flow.archive(archive,n,m,lambda:(hot/'payload'/m['content']).open('rb'),admit_writer=lambda:None)
        manifests.append(m)
    cursor=StreamCursor(flow,dict(packaging=dict(packages_per_policy_release=3),
                       consume=dict(recovery_checkpoint_every_packages=2)),tail=False)
    for n in range(2):
        m,_=flow.next_package(archive,inbox,n)
        assert cursor.advance(m,True)==bool(n)
    paths=[flow.archive_payload(archive,n,m) for n,m in enumerate(manifests)]
    unrelated=archive/'payload'/manifests[0]['content']
    unrelated.parent.mkdir();unrelated.write_bytes(b'historical shared object')
    backup=dict(sha256=identity('independent checkpoint archive'))
    try:flow.retire_prefix(archive,dict(cursor.state,package_chain=identity('wrong prefix')),backup)
    except ValueError:pass
    else:raise AssertionError('foreign checkpoint retired a package')
    assert all(p.is_file() for p in paths)
    unlink=Path.unlink
    def interrupt(path,*args,**kwargs):
        if path==paths[0]:raise OSError('interrupted before unlink')
        return unlink(path,*args,**kwargs)
    with patch.object(Path,'unlink',interrupt):
        try:flow.retire_prefix(archive,cursor.state,backup)
        except OSError:pass
        else:raise AssertionError('unlink interruption was swallowed')
    assert flow.retired(archive,0,manifests[0]) and paths[0].is_file()
    assert flow.retire_prefix(archive,cursor.state,backup)==sum(m['bytes'] for m in manifests[:2])
    assert flow.retire_prefix(archive,cursor.state,backup)==0
    assert [p.is_file() for p in paths]==[False,False,True] and unrelated.is_file()
    cursor.verify_prefix(archive)
    for n,m in enumerate(manifests[:2]):
        assert read(flow.archive_proof(archive,n,m))['content']==m['content']
        try:flow.next_package(archive,inbox,n)
        except ValueError as exc:assert 'retired' in str(exc)
        else:raise AssertionError('stale cursor loaded a retired package')
        def forbidden():raise AssertionError('retired slot was fetched again')
        flow.archive(archive,n,m,forbidden,admit_writer=lambda:None)
    assert flow.next_package(archive,inbox,2)[1]==paths[2]


def archive_completion(root,reader,*,pin,write):
    """Run the real archive transport, CAS install and retirement on temporary files."""
    import checkpoint_archive as archiver
    import storage
    from package_flow import encode,mkdir,syncdir
    slots=[[dict(recording=str(i),group=str(i))] for i in range(3)]
    settings=dict(packaging=dict(packages_per_policy_release=3),
                  consume=dict(recovery_checkpoint_every_packages=2))
    flow=Flow(dict(run='archive-test',stream='P',generation=0,purpose='fresh_generation',
        queue_retention='after_archived_checkpoint',anchor=identity('policy'),contract=identity('contract'),
        validator='test',publisher='test',scope='P',slots=slots,fence='test',actor_geometry=dict(world=8),
        roster_digest=identity(slots),environment_digest=identity('env'),upstream_vector_digest=identity('up')))
    hot=root/'producer';queue=root/'archives/finite-packages';inbox=root/'inbox'
    cursor=StreamCursor(flow,settings,tail=False)
    payloads=[]
    for n,(slot,) in enumerate(slots):
        manifest=flow.seal(hot,n,[dict(slot,node='P',anchor=flow.g['anchor'])],fence='test')
        source=hot/'payload'/manifest['content']
        flow.archive(queue,n,manifest,lambda:source.open('rb'),admit_writer=lambda:None)
        payloads.append(flow.archive_payload(queue,n,manifest))
        if n<2:
            flow.next_package(queue,inbox,n)
            cursor.advance(manifest,True)
    role_boot='fixture-trainer-boot'
    area=root/'fixture-trainer/hot/resident/results/000001'
    cp=area/'step-2'
    peers=[write(area/f'rank-{i}'/'LIVE.json',dict(rank=i)) for i in range(8)]
    write(area/'OBSERVATION.json',dict(clock=cursor.state))
    rank_files=[]
    for rank in range(8):
        files=[f'jev-master-rank-{rank}.pt',f'replay-rng-rank-{rank}.pt']
        if rank==0:
            files+=['lora_adapter/adapter_model.safetensors','lora_adapter/adapter_config.json']
        rank_files.append(dict(rank=rank,files={name:write(cp/name,dict(name=name))['sha256'] for name in files}))
    contract=dict(generation=flow.key,purpose='fresh_generation')
    state=dict(kind='lora_training_state',storage_mode='lora_training_state',recoverable=True,step=2,
        clock=cursor.state,contract=contract,world_size=8,ranks=rank_files,
        scheduler={},training_lineage={},source_identity={},base_identity={})
    ck=write(cp/'COMMITTED.json',state)
    closure=dict(generation=flow.key,sequence=1,through=1,step=2,checkpoint=ck,
                 clock=cursor.state,contract=identity(contract))
    close_shared_boundary(area,cp,ck,peers,closure,terminal=False,anchor=flow.g['anchor'],
        boot=role_boot,run_id=flow.g['run'],read=archiver.read,pin=pin,write=write,seal=None)
    directory=root/'client'
    staging=directory/'archive'
    staging.mkdir(parents=True)
    guard=root/'retention.guard';guard.touch()
    experiment=dict(schema='finite-experiment-v1',producer_plan=dict(run=flow.g['run']),consumer=dict(tail=False),
        roles=dict(archive_min_free_bytes=1,settings_ref=write(root/'SETTINGS.json',settings),
                   archive=dict(archive_root=str(queue),retention_guard=str(guard))))
    config=dict(run_id=flow.g['run'],output_root=str(directory),
        archive=dict(root=str(root),full_checkpoint=True,local_staging_bytes=0,
                     client_source_ref={},acceptance_ref={}))
    config,_=archiver.bind_finite_queue(config,experiment,write(root/'GENERATION.json',flow.g))
    plan=dict(host='npu',target=str(root/'fixture-trainer'),task_identity='finite-000001',
              job=dict(source_boot=role_boot,task=dict(finite_boundary=dict(run=flow.g['run'],sequence=1))))
    with (staging/'closed-return.tar').open('wb') as out:
        reader.emit(area,out,1<<20,expected_boot=role_boot)
    complete=root/'archives'/flow.g['run']/plan['task_identity']/'COMPLETE.json'
    fail_commit=True
    def commitfile(path,raw):
        if fail_commit and path==complete:raise OSError('interrupted checkpoint commit')
        path.write_bytes(raw)
        with path.open('rb') as file:
            import os
            os.fsync(file.fileno())
        syncdir(path.parent)
    primitives=dict(mkdir=mkdir,syncdir=syncdir,commitfile=commitfile,encode=encode)
    with patch.object(archiver,'primitives',return_value=primitives), patch.object(archiver,'sha',return_value=identity('pins')), \
         patch.object(storage,'environment'), patch.object(storage.storage,'check_paths'):
        try:archiver.archive_transport(config,directory,plan)
        except OSError as error:assert str(error)=='interrupted checkpoint commit'
        else:raise AssertionError('retirement ran without a committed checkpoint')
        assert all(path.is_file() for path in payloads) and not complete.exists()
        fail_commit=False
        ref=archiver.archive_transport(config,directory,plan)
        assert ref==pin(complete) and archiver.archive_transport(config,directory,plan)==ref
    assert (staging/'QUEUE-RETIRED.json').is_file()
    assert [path.is_file() for path in payloads]==[False,False,True]
    assert all((area/'step-2'/name).is_file() for rank in rank_files for name in rank['files'])


def run():
    path=Path(__file__).resolve().parent.parent/'rl-ready-window-configuration/source/pull_closed.py'
    sys.path.append(str(path.parent))
    import dependencies
    spec=importlib.util.spec_from_file_location('finite_pull_reader',path)
    reader=importlib.util.module_from_spec(spec);spec.loader.exec_module(reader)
    def pin(p):
        b=p.read_bytes()
        return dict(path=str(p),bytes=len(b),sha256=hashlib.sha256(b).hexdigest())
    def read(ref):return json.loads(Path(ref['path']).read_bytes())
    def write(path,value):put(path,value);return pin(path)
    def seal(ref,out,*,fresh_commit):
        assert fresh_commit
        pub=write(out/'publication.json',dict(checkpoint_ref=ref))
        return write(out/'policy.json',dict(publication_ref=pub,asset_manifest_ref=write(out/'assets.json',{})))
    with tempfile.TemporaryDirectory() as tmp:
        closed_stream_exit(Path(tmp))
        retired_prefix(Path(tmp))
        # This source overlay is one level deeper than its assembled runtime.
        with patch.object(dependencies,'ROOT',path.parents[3]):
            archive_completion(Path(tmp)/'integration',reader,pin=pin,write=write)
        for n in (0,1):
            root=Path(tmp)/'results'/f'{n:06d}';cp=root/f'step-{n+1}'
            obs=write(root/'OBSERVATION.json',{'step':n+1})
            peers=[write(root/f'rank-{i}'/'LIVE.json',{'rank':i}) for i in range(8)]
            shards={f'master-{i}':write(cp/f'master-{i}',{'rank':i}) for i in range(8)}
            ck=write(cp/'COMMITTED.json',dict(ranks=[dict(rank=i,files={k:ref['sha256']}) for i,(k,ref) in enumerate(shards.items())]))
            closure=dict(clock={'through':n},generation='fixture',through=n,checkpoint=ck)
            proposal=close_shared_boundary(root,cp,ck,peers,closure,terminal=bool(n),anchor='fixture',
                boot='test',run_id='fixture',read=read,pin=pin,write=write,seal=seal)
            assert (proposal is not None)==bool(n)
            output=io.BytesIO();reader.emit(root,output,1<<20,expected_boot='test')
            output.seek(0)
            with tarfile.open(fileobj=output) as ar:
                manifest=json.load(ar.extractfile('MANIFEST.json'))
                for ref in [*shards.values(),*peers,obs,ck]:
                    assert ref in manifest['files'].values() and manifest['objects'][ref['sha256']]['bytes']==ref['bytes']
                assert manifest['closure']['return_sha256']==pin(root/'RETURN.json')['sha256']
            (cp/'master-0').write_bytes(b'changed')
            try:reader.emit(root,io.BytesIO(),1<<20)
            except (AssertionError,ValueError):pass
            else:raise AssertionError('corrupted checkpoint shard accepted by original reader')
    return dict(archive_reader='original resident CAS',cpu_boundaries=2,only_tail_proposed=True,
                corruption_rejected=True,failed_stream_did_not_publish=True,queue_retirement=True,
                original_archive_completion=True,interrupted_checkpoint_preserved_queue=True)


if __name__=='__main__':print(json.dumps(run(),sort_keys=True))
