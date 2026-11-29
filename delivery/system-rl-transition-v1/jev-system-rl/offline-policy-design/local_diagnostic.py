"""A small archived historical draw stream on local durable disk, never a release or a shared READY."""
import hashlib
from pathlib import Path
from package_flow import read
from reward_kernel import check


def validate(flow, root, bundle, *, host):
    root=Path(root)
    check(root.is_absolute() and root==root.resolve() and root==bundle/'local-package'
          and root.is_dir() and flow.g.get('purpose')=='historical_offline_diagnostic'
          and flow.g['generation']==0 and len(flow.g['slots'])==1,'historical replay is restricted to one optimizer step')
    manifests=[]
    for n in range(len(flow.g['slots'])):
        p=flow.index(root,'sealed',n)
        check(p==p.resolve(),'redirected seal')
        m=read(p);flow._check_manifest(m,n)
        obj=root/'payload'/m['content']
        check(obj==obj.resolve() and obj.is_file() and obj.stat().st_size==m['bytes'],'missing local package')
        if host:
            with obj.open('rb') as f:
                check(hashlib.file_digest(f,'sha256').hexdigest()==m['content'],'damaged local replica')
        manifests.append(m)
    return manifests
