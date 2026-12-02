"""Bounded read-only SSH pull for the independent archive owner."""
import hashlib
import json
import math
import os
import re
import shlex
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from threading import Timer

from package_flow import encode,install,put,syncdir,temporary
from reward_kernel import check


class ClosedPull:
    def __init__(self, config, producer, flow):
        self.root=config['source_root'];self.host=config['host'];self.timeout=config['timeout_seconds']
        self.max_bytes=config['max_package_bytes'];self.producer=producer;self.flow=flow
        check(Path(self.root).is_absolute() and '..' not in Path(self.root).parts and
              re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_@.\-]*',self.host) and
              type(self.timeout) in (int,float) and 0<self.timeout<=86400 and
              type(self.max_bytes) is int and self.max_bytes>0,'invalid finite closed-pull binding')
        self.reader=Path(__file__).with_name('read_sealed_package.py').read_text()

    def command(self, request):
        compact=lambda value:encode(value).decode().strip()
        argv=['python3','-B','-c',self.reader,self.root,compact(self.producer),str(len(self.flow.g['slots'])),
              compact(request),str(self.max_bytes)]
        return ['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=8',self.host,shlex.join(argv)]

    def index(self, ordinals):
        out={}
        for start in range(0,len(ordinals),128):
            wanted=ordinals[start:start+128]
            cmd=self.command(dict(mode='index',ordinals=wanted))
            with self.stream(cmd) as stdout:
                raw=stdout.read(16384*(1+len(wanted))+1)
            check(len(raw)<=16384*(1+len(wanted)),'oversized closed source index')
            doc=json.loads(raw)
            check(doc['producer']==self.producer or doc==dict(producer=None,sealed={}),
                  'wrong remote producer identity')
            for n,m in doc['sealed'].items():
                check(n==str(int(n)) and int(n) in wanted,'foreign ordinal in sealed source index')
                self.flow._check_manifest(m,int(n));out[int(n)]=m
        return out

    def stream(self, cmd):
        return stream(cmd,self.timeout)

    def open(self,n,manifest):
        self.flow._check_manifest(manifest,n)
        return self.stream(self.command(dict(mode='object',ordinal=n,manifest=manifest)))


@contextmanager
def stream(cmd,timeout):
    with subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE) as process:
        def kill():
            if process.poll() is None:process.kill()
        timer=Timer(timeout,kill);timer.daemon=True;timer.start()
        try:
            yield process.stdout
            check(process.wait(timeout=timeout)==0,'closed producer pull failed or timed out')
        finally:
            timer.cancel();kill()


def pull_registration(config,provenance,root):
    """Copy only an immutable registration; no raw replies or unfinished files."""
    from finite_groups import identity
    plan=config['producer_plan'];placement=config['capture_placement']
    transport=config['roles']['archive']['closed_pull']
    host=transport['host'];timeout=transport['timeout_seconds']
    remote=Path(plan['output_root'])
    check(remote.is_absolute() and '..' not in remote.parts and
          re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_@.\-]*',host) and
          type(timeout) in (int,float) and 0<timeout<=86400,'invalid registration pull route')
    limit=32<<20
    reader=r"""import json,sys
from pathlib import Path
root=Path(sys.argv[1]);limit=int(sys.argv[3])
boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
if root!=root.resolve() or boot!=sys.argv[2]:raise ValueError('registration source boot/path mismatch')
names=['REGISTERED.json','GENERATION.json','SOURCE-BINDINGS.json']
if not (root/names[0]).is_file():
    print('null')
else:
    out={}
    for name in names:
        p=root/name
        if p!=p.resolve() or not p.is_file():raise ValueError('registration member redirected or missing')
        size=p.stat().st_size
        if size>limit:raise ValueError('registration over transfer limit')
        out[name]=json.loads(p.read_bytes());limit-=size
    print(json.dumps(out,separators=(',',':'),allow_nan=False))
"""
    remote_cmd=shlex.join(['python3','-B','-c',reader,str(remote),placement['producer_boot'],str(limit)])
    argv=['ssh','-T','-o','BatchMode=yes','-o','ConnectTimeout=8',host,remote_cmd]
    with stream(argv,timeout) as f:raw=f.read(limit+1)
    check(len(raw)<=limit,'oversized finite registration')
    doc=json.loads(raw)
    if doc is None:return False
    registration=doc['REGISTERED.json'];g=doc['GENERATION.json'];bindings=doc['SOURCE-BINDINGS.json']
    check(registration['plan']==identity(plan) and registration['generation']==identity(g) and
          registration['provenance']==provenance and g['source_digest']==identity(bindings) and
          g['purpose']=='fresh_generation' and
          set(registration['capture_admissions'])==(set() if g.get('supply')=='teacher_forced' else set(plan['capture_sessions'])) and
          {s['boot_id'] for s in g['capture_sources'].values()}=={placement['producer_boot']},
          'transferred registration differs from configured producer')
    for n in ('SOURCE-BINDINGS.json','GENERATION.json','REGISTERED.json'):put(root/n,doc[n])
    return True


def ensure_registration(config,provenance,root):
    if (root/'REGISTERED.json').is_file():return
    from package_roles import require_local
    cfg = config['roles']['archive']
    if not root.is_dir():
        # A new independent client has no mirror yet. Provision only the
        # configured leaf on its verified local disk.
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        check(root.is_absolute() and root == root.resolve()
              and str(root) == config['roles']['registration_root']
              and boot == cfg['boot_id'] != config['capture_placement']['producer_boot'],
              'invalid registration mirror or archive boot')
        require_local(root.parent,cfg['budget_bytes'])
        root.mkdir(mode=0o700,exist_ok=True)
        syncdir(root.parent)
    require_local(root,cfg['budget_bytes'])
    # Teacher forcing has no capture preparation window. The archive role
    # already supplies its bounded idle lifetime for waiting on the producer.
    placement=config['capture_placement']
    wait=placement.get('wait_seconds',cfg.get('idle_seconds'))
    check(type(wait) in (int,float) and math.isfinite(wait) and wait>0,'invalid registration wait limit')
    deadline=time.monotonic()+wait
    while not (root/'REGISTERED.json').is_file() and not pull_registration(config,provenance,root):
        remaining=deadline-time.monotonic()
        check(remaining>0 and time.time()<cfg['deadline_epoch'],'producer did not register within the configured lifetime')
        time.sleep(min(remaining,cfg['poll_seconds']))


def registered_settings(config, root):
    """Mirror the exact settings pinned by the producer and archive roles."""
    plan = config['producer_plan']
    archive = config['roles']['archive']
    ref = plan['settings_ref']
    source = Path(ref['path'])
    limit = 1 << 20
    check(config['roles']['settings_ref'] == ref
          and source.is_absolute() and '..' not in source.parts
          and type(ref['bytes']) is int and 0 < ref['bytes'] <= limit
          and re.fullmatch(r'[a-f0-9]{64}', ref['sha256']),
          'unbound registration settings')
    target = root / ('SETTINGS-' + ref['sha256'] + '.json')
    if not target.is_file():
        transport = archive['closed_pull']
        host = transport['host']
        timeout = transport['timeout_seconds']
        check(re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_@.\-]*', host)
              and type(timeout) in (int, float) and 0 < timeout <= 86400,
              'invalid settings pull route')
        reader = """import sys
from pathlib import Path
path = Path(sys.argv[1])
boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
if boot != sys.argv[2] or path != path.resolve() or not path.is_file():
    raise ValueError('registered settings source boot or path changed')
with path.open('rb') as stream:
    sys.stdout.buffer.write(stream.read(int(sys.argv[3]) + 1))
"""
        command = shlex.join(['python3', '-B', '-c', reader, str(source),
                              config['capture_placement']['producer_boot'], str(ref['bytes'])])
        with stream(['ssh', '-T', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=8', host, command], timeout) as handle:
            data = handle.read(ref['bytes'] + 1)
        check(len(data) == ref['bytes'] and hashlib.sha256(data).hexdigest() == ref['sha256'],
              'transferred settings differ from the registration')
        json.loads(data)
        with temporary(root) as (pending, output):
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
            install(pending, target)
    check(target == target.resolve(), 'redirected settings mirror')
    data = target.read_bytes()
    check(len(data) == ref['bytes'] and hashlib.sha256(data).hexdigest() == ref['sha256'],
          'local settings mirror changed')
    return target
