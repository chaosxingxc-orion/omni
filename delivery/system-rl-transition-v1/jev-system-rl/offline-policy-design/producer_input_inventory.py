"""Project and verify exactly the frozen TRAIN input members needed by this run."""
import argparse
import hashlib
import json
from pathlib import Path


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def leaf(ref):
    p=Path(ref['path'])
    require(p.is_absolute() and p==p.resolve() and p.is_file() and type(ref['bytes']) is int and ref['bytes']>=0,
            'input leaf is not an immutable absolute file')
    return p


def collect(plan):
    from training_references import transport_window
    require(plan['schema']=='finite-static-run-plan-v1' and plan['dispatchable'] is False and
            plan['model_calls']==plan['optimizer_updates']==0,'frozen input plan required')
    windows=[];files={}
    for window in plan['windows']:
        stage=transport_window(window)
        require(stage and stage.get('capture_leaves'),'cannot locate compact TRAIN screen dependencies')
        windows.append(dict(ref=window,count=stage['selected_count']))
        for ref in (*stage['leaves'],*stage['records'],*stage['capture_leaves']):
            p=leaf(ref);name=str(p)
            require(p.stat().st_size==ref['bytes'] and files.setdefault(name,ref)==ref,'conflicting input size or digest')
    require(sum(w['count'] for w in windows)==plan['recordings'],'staged roster differs from frozen plan')
    return dict(schema='finite-producer-input-inventory-v1',windows=windows,files=files,
                bytes=sum(ref['bytes'] for ref in files.values()),recordings=plan['recordings'])


def verify(inventory, root):
    require(inventory['schema']=='finite-producer-input-inventory-v1' and root==root.resolve() and root.is_dir(),
            'invalid prepared input root')
    files=inventory['files'];total=0
    for name,ref in files.items():
        path=Path(name)
        require(name==ref['path'] and path.is_absolute() and '..' not in path.parts and len(path.parts)>1,
                'unsafe frozen logical input path')
        p=root/path.relative_to('/')
        require(p==p.resolve() and p.is_file() and p.stat().st_size==ref['bytes'],'missing or changed staged input')
        with p.open('rb') as f:
            require(hashlib.file_digest(f,'sha256').hexdigest()==ref['sha256'],'staged input digest differs')
        total+=ref['bytes']
    require(total==inventory['bytes'],'staged inventory byte count differs')
    return dict(schema='finite-producer-input-readback-v1',files=len(files),bytes=total,
                recordings=inventory['recordings'],windows=len(inventory['windows']),
                boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(),
                model_calls=0,runtime_registration=False)


if __name__=='__main__':
    cli=argparse.ArgumentParser(description=__doc__)
    sub=cli.add_subparsers(dest='mode',required=True)
    create=sub.add_parser('collect');create.add_argument('plan',type=Path);create.add_argument('output',type=Path)
    readback=sub.add_parser('verify');readback.add_argument('inventory',type=Path);readback.add_argument('root',type=Path)
    a=cli.parse_args()
    if a.mode=='collect':
        from package_flow import put
        inventory=collect(json.loads(a.plan.read_bytes()))
        put(a.output/'INPUT-INVENTORY.json',inventory)
        print(json.dumps(dict(files=len(inventory['files']),bytes=inventory['bytes'],recordings=inventory['recordings'])))
    else:
        print(json.dumps(verify(json.loads(a.inventory.read_bytes()),a.root),sort_keys=True))
