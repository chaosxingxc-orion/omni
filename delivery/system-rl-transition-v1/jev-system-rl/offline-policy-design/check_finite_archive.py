"""Exercise the unchanged resident archive reader on an intermediate and a final finite boundary."""
import hashlib
import importlib.util
import io
import json
import tarfile
import tempfile
from contextlib import contextmanager
from pathlib import Path
from finite_resident import close_shared_boundary
from finite_groups import identity
from package_flow import Flow,put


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


def run():
    path=Path(__file__).resolve().parent.parent/'rl-ready-window-configuration/source/pull_closed.py'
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
                corruption_rejected=True,failed_stream_did_not_publish=True)


if __name__=='__main__':print(json.dumps(run(),sort_keys=True))
