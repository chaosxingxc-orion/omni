"""Host-only fencing for the original resident launcher; called while holding its resource lock."""
import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from package_flow import put, read
from finite_groups import identity
from reward_kernel import check


def inspect_container(cid):
    check(re.fullmatch('[0-9a-f]{64}',cid) is not None,'invalid prior container id')
    return json.loads(subprocess.check_output(['docker','inspect','--type','container',cid]))[0]


def verify_owner(spec,bundle,guard,*,inspect=inspect_container):
    cmd=spec['restore_command'];owner=Path(cmd['owner'])
    check(owner==owner.resolve() and owner.parent==bundle.parent and owner!=bundle,'foreign recovery owner')
    hot=owner/'hot';resident=hot/'resident'
    def local(path):
        check(path==path.resolve() and path.is_file(),'missing or redirected owner receipt')
        return path
    config=local(owner/'TRAIN.local.json').read_bytes();old=json.loads(config)
    intent,container,ex,who=[read(local(path)) for path in
        (hot/'INTENT.json', hot/'CONTAINER.json', hot/'EXIT.json',resident/'OWNER.json')]
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    check(boot==spec['boot_id']==old['boot_id']==intent['boot_id']==who['boot']
          and old['existing_guard']==spec['existing_guard'] and Path(old['existing_guard']).stat().st_ino
          ==os.fstat(guard.fileno()).st_ino==intent['guard_inode']
          and intent['config_sha256']==hashlib.sha256(config).hexdigest() and Path(old['hot'])==hot
          and old['continuous_actor']['run_id']==spec['continuous_actor']['run_id']==who['run_id']
          and old['finite_stream']['generation_ref']==spec['finite_stream']['generation_ref']
          and old['finite_stream']['archive_root']==spec['finite_stream']['archive_root']
          and old['image']==spec['image']==intent['image'] and old['devices']==spec['devices']==intent['devices']
          and old['lineage']==spec['lineage'],'predecessor config, run, lease or boot differs')
    cid=container['container_id']
    check(cid==ex['container_id'] and not (resident/'END.json').exists() and ex['complete_ranks']==0
          and (ex['exit_code']!=0 or ex['failure']),'completed or unaccounted worker cannot be resumed')
    state=inspect(cid)
    check(state['Id']==cid and state['State']['Status']=='exited' and state['State']['Running'] is False
          and state['State']['ExitCode']==ex['exit_code'],'predecessor container is not verifiably terminal')
    n=cmd['sequence'];area=resident/'results'/f'{n:06d}'
    closed=read(local(area/'CLOSED.json'))
    if closed['generation']==who['generation']:
        check(closed['contract']==who['contract'],'closure belongs to a different owner')
    else:
        moved=read(local(resident/'transitions'/(who['generation']+'.json')))
        check(moved['checkpoint'] and closed.get('source_boot')==boot and closed.get('run_id')==who['run_id']
              and closed.get('sequence')==n,'no source owner or applied generation transition')
    # Only this run's direct result children, never a host/checkpoint-tree scan.
    for folder in area.parent.iterdir():
        check(folder.is_dir() and folder==folder.resolve() and re.fullmatch('[0-9]{6,}',folder.name),
              'unexpected resident result entry')
        if int(folder.name)>n:
            check(not (folder/'CLOSED.json').exists() and not any(folder.glob('step-*/COMMITTED.json')),
                  'newer closed or unreconciled committed checkpoint exists')
    return owner


def claim(spec,bundle,guard,config_sha):
    from package_flow import mkdir
    check(bundle==bundle.resolve() and not (bundle/'hot').exists(),'output already claimed')
    # One initial consumer per logical run/stream/generation, even across a different bundle
    # name. Each exited owner can name at most one successor. Repeated identical staging
    # after a pre-container failure can reuse its own claim, never somebody else's.
    f=spec['finite_stream'];ref=f['generation_ref'];gp=bundle/Path(ref['path']).name
    raw=gp.read_bytes();check(hashlib.sha256(raw).hexdigest()==ref['sha256'],'generation changed before claim')
    gen=json.loads(raw);series=identity([gen['run'],gen['stream'],gen['generation']])
    path=bundle.parent/'.finite-owners'/series
    check(path==path.resolve(),'redirected owner registry')
    mkdir(path)
    if 'restore_command' in spec:
        # Re-authenticate the checkpoint and archive prefix while the original host
        # guard is held; the earlier read-only preflight cannot authorize handoff.
        from finite_launch import configuration,member,validate_restore
        def read_ref(ref):
            path=Path(ref['path'])
            check(path.parent==Path('/sealed') and spec['files'].get(path.name)==ref['sha256'],
                  'unregistered restore dependency')
            raw=member(bundle,path.name).read_bytes()
            check(hashlib.sha256(raw).hexdigest()==ref['sha256'],'restore dependency changed')
            return json.loads(raw)
        flow,_,settings,_,_,contract=configuration(spec,read_ref)
        validate_restore(spec,bundle,flow,contract,settings)
        prev=verify_owner(spec,bundle,guard)
        parent_config=hashlib.sha256((prev/'TRAIN.local.json').read_bytes()).hexdigest()
        parent_claim=read(path/(parent_config+'.json'))
        check(parent_claim==dict(owner=str(prev),config=parent_config,generation=ref['sha256']),
              'unregistered predecessor')
        edge=path/('after-'+parent_config+'.json')
    else:edge=path/'FIRST.json'
    entry=dict(owner=str(bundle),config=config_sha,generation=ref['sha256'])
    put(edge,entry)
    put(path/(config_sha+'.json'),entry)
