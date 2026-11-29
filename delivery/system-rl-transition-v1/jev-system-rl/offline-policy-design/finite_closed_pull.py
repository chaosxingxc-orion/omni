"""Bounded read-only SSH pull for the independent archive owner."""
import json
import re
import shlex
import subprocess
from contextlib import contextmanager
from pathlib import Path
from threading import Timer

from package_flow import encode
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

    @contextmanager
    def stream(self, cmd):
        with subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=subprocess.PIPE) as process:
            def kill():
                if process.poll() is None:process.kill()
            timer=Timer(self.timeout,kill);timer.daemon=True;timer.start()
            try:
                yield process.stdout
                check(process.wait(timeout=self.timeout)==0,'closed producer pull failed or timed out')
            finally:
                timer.cancel();kill()

    def open(self,n,manifest):
        self.flow._check_manifest(manifest,n)
        return self.stream(self.command(dict(mode='object',ordinal=n,manifest=manifest)))
