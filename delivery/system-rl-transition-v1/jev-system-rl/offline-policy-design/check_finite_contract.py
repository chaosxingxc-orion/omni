"""Adversarial checks for pre-dispatch fitting and locked owner handoff."""
import hashlib,json,tempfile
from pathlib import Path
from finite_groups import pack_groups,identity
from compile_fresh_generation import check_capacity_slots
from finite_owner import verify_owner,claim
from reward_kernel import check


def put(p,obj):
    p.parent.mkdir(parents=True,exist_ok=True);p.write_text(json.dumps(obj,sort_keys=True));return obj


def owner_case(root):
    bundle=root/'successor';owner=root/'predecessor';bundle.mkdir();owner.mkdir()
    guard=root/'guard';guard.touch();hot=owner/'hot';res=hot/'resident';area=res/'results/000001';area.mkdir(parents=True)
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip();cid='a'*64;inode=guard.stat().st_ino
    cfg=dict(boot_id=boot,existing_guard=str(guard),hot=str(hot),image='image:1',devices=list(range(8)),
        lineage='lineage',continuous_actor=dict(run_id='run'),
        finite_stream=dict(generation_ref=dict(path='/sealed/generation.json',sha256='b'*64),archive_root='/local/archive'))
    cbytes=json.dumps(cfg).encode();(owner/'TRAIN.local.json').write_bytes(cbytes)
    put(hot/'INTENT.json',dict(boot_id=boot,guard_inode=inode,config_sha256=hashlib.sha256(cbytes).hexdigest(),
                                image='image:1',devices=list(range(8))))
    put(hot/'CONTAINER.json',dict(container_id=cid))
    put(hot/'EXIT.json',dict(container_id=cid,exit_code=1,failure='injected worker failure',complete_ranks=0))
    put(res/'OWNER.json',dict(boot=boot,run_id='run',generation='gen',contract='contract'))
    put(area/'CLOSED.json',dict(generation='gen',contract='contract'))
    spec=dict(cfg,restore_command=dict(owner=str(owner),sequence=1))
    inspect=lambda _:dict(Id=cid,State=dict(Status='exited',Running=False,ExitCode=1))
    def verify(fake=inspect):
        with guard.open('rb') as held:return verify_owner(spec,bundle,held,inspect=fake)
    assert verify()==owner
    for mutate in ('running','future_commit','successfully_ended'):
        if mutate=='running':
            bad=lambda _:dict(Id=cid,State=dict(Status='running',Running=True,ExitCode=0))
        elif mutate=='future_commit':
            put(res/'results/000002/step-9/COMMITTED.json',dict(step=9))
            bad=inspect
        else:
            (res/'END.json').write_text('{}');bad=inspect
        try:verify(bad)
        except (ValueError,AssertionError,FileNotFoundError):pass
        else:raise AssertionError('unsafe predecessor accepted: '+mutate)
        if mutate=='future_commit':(res/'results/000002/step-9/COMMITTED.json').unlink()
        if mutate=='successfully_ended':(res/'END.json').unlink()
    return dict(valid_closed_failure=1,live_container_rejected=1,newer_checkpoint_rejected=1,
                terminal_success_rejected=1)


def run():
    placement,loads=pack_groups([[5,8,9],[4,5,6],[7,8],[2]],dict(world=2,micro=4,accumulation=2))
    assert len(placement)==4 and len(loads)==2
    for bad in ([[3,4,5,6,7,8,9,10,11]],[[1],[],[2]]):
        try:pack_groups(bad,dict(world=2,micro=4,accumulation=2))
        except ValueError:pass
        else:raise AssertionError('unfittable state was admitted')
    try:pack_groups([[2,2],[2,2],[2,2]],dict(world=2,micro=3,accumulation=1))
    except ValueError:fragmented=True
    else:raise AssertionError('aggregate capacity hid unsplittable whole groups')
    assert len({identity(placement)})==1
    package=[dict(group=str(i)) for i in range(128)]
    reserved={s['group']:{'replicates':4} for s in package}
    eight_card_geometry=dict(world=8,micro=8,accumulation=2)
    check_capacity_slots([package[i:i+32] for i in range(0,len(package),32)],reserved,eight_card_geometry)
    try:check_capacity_slots([package],reserved,eight_card_geometry)
    except ValueError:pass
    else:raise AssertionError('oversized recording package relied on identical rollout actions')
    with tempfile.TemporaryDirectory() as temp:
        root=Path(temp);(root/'owner-case').mkdir();handoff=owner_case(root/'owner-case')
        guard=root/'claim.guard';guard.touch();generation=dict(run='r',stream='P',generation=0)
        raw=json.dumps(generation,separators=(',',':'),sort_keys=True).encode();ref=dict(path='/sealed/generation.json',sha256=hashlib.sha256(raw).hexdigest())
        first=root/'bundle-first';first.mkdir();(first/'generation.json').write_bytes(raw)
        spec=dict(finite_stream=dict(generation_ref=ref))
        with guard.open('rb') as held:claim(spec,first,held,'a'*64)
        second=root/'bundle-second';second.mkdir();(second/'generation.json').write_bytes(raw)
        try:
            with guard.open('rb') as held:claim(spec,second,held,'b'*64)
        except (ValueError,AssertionError):second_owner_rejected=True
        else:raise AssertionError('same generation claimed by a second consumer')
    return dict(pack_groups=4,over_capacity_rejected=3,fragmented_capacity_rejected=fragmented,
                unique_initial_claim=second_owner_rejected,owner_handoff=handoff)

if __name__=='__main__':
    print(json.dumps(run(),sort_keys=True))
