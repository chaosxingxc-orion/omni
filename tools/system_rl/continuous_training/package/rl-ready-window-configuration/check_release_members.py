"""Exercise release boundaries with an adjacent, unlisted checkpoint and source."""
from pathlib import Path
import json,tempfile
from build import source_members,copy_base,pin
from source.release_members import rebind_manifests
from stage_sampled_actor_release import committed_files

def rejected(fn):
    try:fn()
    except (ValueError,FileNotFoundError):return
    raise AssertionError('invalid release accepted')

def check(root):
    src=root/'source';src.mkdir()
    for n in ('selected.py','unrelated.py'):(src/n).touch()
    assert source_members(src,['selected.py'])==[src/'selected.py']
    for names in (['missing.py'],['*.py'],['../escape.py'],['selected.py']*2):
        rejected(lambda:source_members(src,names))
    c=root/'custody';d=c/'step-4';d.mkdir(parents=True)
    (c/'unrelated').write_text('not a checkpoint member')
    (d/'unused').write_text('not a checkpoint member')
    actor=d/'actor.pt';actor.write_bytes(b'closed member')
    receipt=d/'COMMITTED.json'
    receipt.write_text(json.dumps(dict(recoverable=True,world_size=1,ranks=[dict(rank=0,files={'actor.pt':pin(actor)['sha256']})])))
    ref=pin(receipt);assert set(committed_files(c,receipt,ref))=={receipt,actor}
    actor.write_bytes(b'changed');rejected(lambda:committed_files(c,receipt,ref))
    base=root/'base';rel=Path('parents/worker/SOURCE-PINS.json')
    (base/'tree'/rel).parent.mkdir(parents=True);(base/'client').mkdir()
    (base/'tree'/rel).write_text('[]');(base/'tree'/rel.with_name('HISTORICAL.json')).write_text('not JSON')
    out=root/'release';manifests=copy_base(base,out);assert manifests=={rel}
    rebind_manifests(out/'tree',root/'logical',members=manifests)
    jev=root/'jev-checkout';logical_module=jev/'src/multimodal_jev/local_config.py'
    staged=out/'tree/jev/src/multimodal_jev/local_config.py';staged.parent.mkdir(parents=True)
    staged.write_text('def resolve(): return 1\n')
    binding=out/'tree'/rel
    old=dict(path=str(logical_module),sha256='a'*64,bytes=1)
    binding.write_text(json.dumps({'sources':[old],str(logical_module):{'sha256':old['sha256'],'bytes':1}}))
    rebind_manifests(out/'tree',root/'logical',members=manifests,jev_logical_root=jev)
    result=json.loads(binding.read_text());fresh=dict(pin(staged),path=str(logical_module))
    assert result['sources']==[fresh] and result[str(logical_module)]=={k:fresh[k] for k in ('sha256','bytes')}
    staged.unlink();outside=root/'outside.py';outside.write_text('unbound');staged.symlink_to(outside)
    rejected(lambda:rebind_manifests(out/'tree',root/'logical',members=manifests,jev_logical_root=jev))
    print('PASS: explicit sources, checkpoint members, release binding manifests; changed and missing members rejected')

if __name__=='__main__':
    with tempfile.TemporaryDirectory() as tmp:check(Path(tmp))
