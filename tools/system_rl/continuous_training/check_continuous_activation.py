"""Exercise the actual ASGI admission lock around an in-flight old-generation call."""
import argparse,asyncio,json,sys,tempfile
from contextlib import contextmanager
from pathlib import Path
import subprocess
from time import monotonic
from types import SimpleNamespace
from unittest.mock import patch

async def run(mod,root):
    old,new='old','new'
    for version,i in [(old,1),(new,2)]:
        (root/version).write_text(json.dumps({'step':i}))
    oldref,newref=(mod.pin(root/v) for v in (old,new))
    started=asyncio.Event();finish=asyncio.Event()
    class Overlay:
        def __init__(self,*a,**kw):
            self.service_identity=kw['service_identity'];self.switches=0
            self.engine=SimpleNamespace(reset_prefix_cache=self.reset)
        async def reset(self,**kwargs):return True
        async def activate(self,ref,profile):
            self.active={'policy_ref':ref,'policy_version':Path(ref['path']).name,'adapter_id':1+self.switches,
                         'service_identity':self.service_identity}
            self.activation_ref=ref
        async def replace_checkpoint(self,ref,*args):
            assert not started.is_set() or finish.is_set()
            self.switches+=1
            await self.activate(ref,None)
        async def __call__(self,*args):
            version=self.active['policy_version'];started.set()
            await finish.wait();assert self.active['policy_version']==version
            return version
    async def unexpected(*a): raise AssertionError('unexpected business/service invocation')
    async def install(*a): pass
    cfg={'overlay_root':str(root),'endpoint':'test','service_identity':{'pid':1},'policy_ref':oldref,
         'profile_ref':{},'named_rpc_overlay':{'precision_ref':{}}}
    mw=mod.policy_middleware(cfg,{'placeholder':1},Overlay,{'model':'test','bounded_candidate':True},str(root),
        'formal',True,lambda _:True,install)(unexpected)
    async def call(path,peer='127.0.0.1'):
        msgs=[]
        async def send(x): msgs.append(x)
        result=await mw({'type':'http','path':path,'client':(peer,1),'method':'POST'},unexpected,send)
        return result if not msgs else (msgs[0]['status'],json.loads(msgs[-1]['body'] or b'null'))
    control='/_omni/activation'
    assert (await call(control,'192.0.2.1'))[0]==403 and mw.overlay is None
    assert (await call(control))[1]['version']==old and not started.is_set()
    first=asyncio.create_task(call('/v1/chat/completions'));await started.wait()
    (root/'after-step-1.json').write_text('{}')
    with patch.object(mod,'local_successor',return_value=newref):
        change=asyncio.create_task(call(control));await asyncio.sleep(0)
        assert not change.done() and mw.overlay.switches==0
        finish.set();assert await first==old
        assert (await change)[1]['version']==new
        assert (await call(control))[1]['version']==new and mw.overlay.switches==1
        assert await call('/v1/chat/completions')==new
    print(json.dumps(dict(test='ASGI admission with stub engine',old_call_finished=True,
        switched_once=True,control_generated_tokens=0,retry_returns_same_version=True)))


def sync_package(mod, root):
    """Round trip the real wire and receiver without a service or accelerator."""
    import formal_rollout
    from formal_parity import publish_inbox,relocate_inference_sync
    from inference_adapter import SYNC_ASSETS,check_sync
    from service_overlay import check_adapter_geometry
    from io_utils import MODEL,doc,save
    from dependencies import JEV
    source=root/'source';source.mkdir()
    inbox=root/'inbox';inbox.mkdir()
    previous=save(root/'prior.json',dict(kind='branch_initial',version='active',step=0))
    (source/SYNC_ASSETS[0]).write_bytes(b'fixture adapter')
    save(source/SYNC_ASSETS[1],dict(r=256,lora_alpha=512))
    assets=[mod.pin(source/name) for name in SYNC_ASSETS]
    version='checkpoint-sha256:'+assets[0]['sha256']
    policy=dict(model=MODEL,thinking=False,step=8,version=version,assets=assets)
    pub=dict(step=8,assets=assets,artifact_version=version,scientific_contract=dict(generation='test'),
             checkpoint_ref=dict(path='/absent-checkpoint/COMMITTED.json',sha256='1'*64))
    accepted=dict(status='accepted',generation='test',candidate=version)
    def rejected(fn,message):
        try:fn()
        except ValueError as error:assert message in str(error)
        else:raise AssertionError(message)
    checkout=root/'out';target=inbox/'step-8'
    rejected(lambda:relocate_inference_sync(policy,pub,dict(accepted,status='hold'),previous,'active',
                                            checkout,target),'accepted finite boundary')
    successor=relocate_inference_sync(policy,pub,accepted,previous,'active',checkout,target)
    assert {path.name for path in checkout.iterdir()}=={'ADAPTER-SYNC.json',*SYNC_ASSETS}
    config=save(root/'lease.json',dict(hot_root=str(JEV/'src/multimodal_jev')))
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    @contextmanager
    def fixture_lease():
        def command(_, argv, **kwargs):
            return subprocess.run(argv,check=True,timeout=10,**kwargs)
        yield SimpleNamespace(probe=lambda _:dict(boot=boot),command=command),None,None,None
    start=monotonic()
    with patch.object(formal_rollout,'provider_modules',fixture_lease):
        for _ in range(2):
            out=publish_inbox(dict(config=config),dict(policy_overlay=dict(update_mount=str(inbox))),
                              checkout,target,previous,successor,0,wire_format='raw_members_v1')
            assert out['installed']==3
    marker=inbox/'after-step-0.json'
    assert mod.local_successor(inbox,marker,previous)==successor
    assert {path.name for path in target.iterdir()}=={'ADAPTER-SYNC.json',*SYNC_ASSETS}
    manifest=check_sync(doc(successor),successor['path'],model=MODEL,pin=mod.pin)
    check_adapter_geometry(manifest,(256,2))
    rejected(lambda:check_adapter_geometry(manifest,(256,1)),'SCALE_MISMATCH')
    rejected(lambda:mod.local_successor(inbox,marker,dict(previous,sha256='0'*64)),'predecessor changed')
    (target/'COMMITTED.json').write_bytes(b'wrong extra file')
    rejected(lambda:mod.local_successor(inbox,marker,previous),'member roster')
    (target/'COMMITTED.json').unlink()
    (target/SYNC_ASSETS[0]).write_bytes(b'x'*assets[0]['bytes'])
    rejected(lambda:check_sync(manifest,successor['path'],model=MODEL,pin=mod.pin),'asset changed')
    print(json.dumps(dict(test='inference sync wire',members=3,successor_step=8,idempotent=True,
        hold_rejected=True,wrong_parent_rejected=True,wrong_scale_rejected=True,
        extra_member_rejected=True,tampering_rejected=True,seconds=monotonic()-start)))


if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--release',type=Path,required=True);p.add_argument('--scratch',type=Path,required=True)
    a=p.parse_args();sys.path[:0]=[str(a.release/'tree/parents/jev-system-rl/implementation'),
                                 str(a.release/'tree/parents/policy-iteration-successor')]
    import service_bootstrap
    with tempfile.TemporaryDirectory(dir=a.scratch) as tmp: asyncio.run(run(service_bootstrap,Path(tmp)))
    with tempfile.TemporaryDirectory(dir=a.scratch) as tmp: sync_package(service_bootstrap,Path(tmp))
