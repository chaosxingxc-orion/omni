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


def _verify_exited_owner(spec,bundle,guard,previous,*,inspect,allow_yield=False):
    owner=Path(previous)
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
    ended=resident/'END.json'
    yielded=read(local(ended)) if allow_yield and ended.is_file() else None
    failed=not ended.exists() and ex['complete_ranks']==0 and (ex['exit_code']!=0 or ex['failure'])
    check(cid==ex['container_id'] and (failed or (
          yielded and yielded.get('schema')=='finite-boundary-yield-v1'
          and yielded.get('status')=='waiting_for_policy_boundary'
          and yielded.get('active_policy_unchanged') is True
          and ex['exit_code']==0 and ex['failure'] is None
          and ex['complete_ranks']==len(spec['devices']))),
          'completed or unaccounted worker cannot be resumed')
    state=inspect(cid)
    check(state['Id']==cid and state['State']['Status']=='exited' and state['State']['Running'] is False
          and state['State']['ExitCode']==ex['exit_code'],'predecessor container is not verifiably terminal')
    return owner, old, who, yielded


def verify_failed_owner(spec,bundle,guard,previous,*,inspect=inspect_container):
    return _verify_exited_owner(spec,bundle,guard,previous,inspect=inspect)[:3]


def verify_owner(spec,bundle,guard,*,inspect=inspect_container,validated=None):
    cmd=spec['restore_command']
    owner, _, who, yielded = _verify_exited_owner(spec,bundle,guard,cmd['owner'],
                                                   inspect=inspect,allow_yield=True)
    resident=owner/'hot/resident'
    boot=spec['boot_id']
    def local(path):
        check(path==path.resolve() and path.is_file(),'missing or redirected owner receipt')
        return path

    n=cmd['sequence'];area=resident/'results'/f'{n:06d}'
    closed=read(local(area/'CLOSED.json'))
    if yielded is not None:
        check(validated is not None, 'yield requires a validated restore and archived transition')
        flow, contract, settings, cp = validated
        from finite_transition import advance, checkpoint_context
        archive=Path(spec['finite_stream']['archive_root'])
        rec=read(local(cp/'COMMITTED.json')); proposal=read(local(area/'CANDIDATE.json'))
        current, current_contract, cursor=checkpoint_context(flow,contract,settings,archive,rec)
        check(current_contract.get('boundary_worker')=='yield_for_scoring'
              and yielded['sequence']==n and yielded['clock']==rec['clock']==closed['clock']
              and yielded['recovery']==closed['checkpoint']==proposal['checkpoint_ref']
              and yielded['candidate_ref']==dict(path=str(area/'CANDIDATE.json'),
                  sha256=hashlib.sha256((area/'CANDIDATE.json').read_bytes()).hexdigest(),
                  bytes=(area/'CANDIDATE.json').stat().st_size)
              and proposal['generation']==current.key and proposal['clock']==cursor.state,
              'released worker does not own the selected committed policy boundary')
        msg=read(local(archive/current.key/'NEXT.json'))
        advance(current,cursor.state,current_contract,closed['checkpoint'],msg,settings)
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


def verify_initial_retry(spec, bundle, guard):
    """Keep the original claim and allow one successor before any result was durable."""
    from package_flow import Flow

    owner, old, who = verify_failed_owner(spec, bundle, guard, spec['retry_initial_owner'])
    before = old['finite_stream']
    after = spec['finite_stream']
    check('initial_actor' in spec and spec['initial_actor'] == old.get('initial_actor')
          and spec['continuation'] == old['continuation'] == {'prior_step': 0}
          and 'anchor_score_only' not in before and 'anchor_score_only' not in after
          and {k: v for k, v in before.items() if k != 'padded_tokens_per_rank'}
          == {k: v for k, v in after.items() if k != 'padded_tokens_per_rank'}
          and old['training'] == spec['training'] and old['actor_batch'] == spec['actor_batch'],
          'initial retry changed the registered training inputs')
    generation = read(bundle / Path(after['generation_ref']['path']).name)
    flow = Flow(generation)
    resident = owner / 'hot/resident'
    ready = resident / 'READY.json'
    check(ready == ready.resolve() and read(ready) ==
          {'generation': flow.key, 'clock': {'generation': flow.key, 'through': -1,
           'successful_optimizer_steps': 0, 'package_chain': identity([])}}
          and who['generation'] == flow.key
          and not list((resident / 'results').glob('*')) and not (resident / 'transitions').exists(),
          'initial retry requires an unchanged zero-step durable state')
    return owner


def verify_anchor_retry(spec, bundle, guard, *, inspect=inspect_container):
    """Retry an exited scorer with no published score, under its original claim."""
    owner=Path(spec['retry_anchor_owner'])
    check(owner.is_absolute() and owner==owner.resolve() and owner.parent==bundle.parent
          and owner!=bundle, 'foreign anchor retry owner')
    hot=owner/'hot'
    def local(path):
        check(path==path.resolve() and path.is_file(),'missing or redirected anchor retry receipt')
        return path.read_bytes()
    raw=local(owner/'TRAIN.local.json')
    old=json.loads(raw)
    intent, container, ex = (json.loads(local(hot/name)) for name in ('INTENT.json','CONTAINER.json','EXIT.json'))
    cid=container['container_id']
    mode=spec['finite_stream']
    check('anchor_score_only' in mode and 'initial_actor' in spec and 'restore_command' not in spec
          and 'retry_initial_owner' not in spec
          and old['hot']==str(hot) and hot==hot.resolve()
          and all(old[k]==spec[k] for k in ('boot_id','initial_actor','devices','finite_stream',
                  'continuous_actor','existing_guard','image','training','actor_batch','lineage'))
          and spec['boot_id']==Path('/proc/sys/kernel/random/boot_id').read_text().strip()==intent['boot_id']
          and intent['config_sha256']==hashlib.sha256(raw).hexdigest()
          and intent['guard_inode']==os.fstat(guard.fileno()).st_ino==Path(spec['existing_guard']).stat().st_ino
          and intent['image']==spec['image'] and intent['devices']==spec['devices']
          and cid==ex['container_id'] and ex['complete_ranks']==0 and (ex['exit_code']!=0 or ex['failure'])
          and not (hot/'resident').exists()
          and not (hot/'anchor-receipts').exists() and not (hot/'anchor-scores').exists(),
          'anchor retry requires the same registered inputs and no published scores')
    obj=inspect(cid);state=obj['State']
    check(obj['Id']==cid and obj['Image']==spec['image'] and obj['Name']=='/'+old['name']
          and state['Status']=='exited' and not state['Running'] and state['ExitCode']==ex['exit_code'],
          'previous anchor container has no verified terminal state')
    return owner


def anchor_owner_series(generation, mode):
    key=[generation['run'],generation['stream'],generation['generation'],'anchor_score_only']
    fitted=mode.get('fitted_policy')
    if fitted is not None and fitted['policy']['sha256']!=generation['anchor']:
        key.append(fitted['policy']['sha256'])
    return identity(key)


def anchor_score_owner(initial, flow):
    """Follow committed scorer attempts, using claims rather than directory scans."""
    def verified(owner, expected=None):
        p=owner/'TRAIN.local.json'
        check(owner.parent==initial.parent and owner==owner.resolve()
              and p==p.resolve() and p.is_file(), 'invalid scorer owner')
        data=p.read_bytes()
        digest=hashlib.sha256(data).hexdigest()
        spec=json.loads(data)
        ref=spec['finite_stream']['generation_ref']
        g=owner/Path(ref['path']).name
        check((expected is None or expected==digest) and g==g.resolve()
              and hashlib.sha256(g.read_bytes()).hexdigest()==ref['sha256']
              and identity(read(g))==flow.key, 'scorer owner has a different registration')
        return spec,dict(owner=str(owner),config=digest,generation=ref['sha256'])

    spec, entry=verified(initial)
    mode=spec['finite_stream']['anchor_score_only']
    registry=initial.parent/'.finite-owners'/anchor_owner_series(flow.g,mode)
    check(registry==registry.resolve() and read(registry/'FIRST.json')==entry,
          'scorer is not the registered first owner')
    visited=set()
    owner=initial
    while True:
        digest=entry['config']
        marker=registry/(digest+'.json')
        check(digest not in visited and marker==marker.resolve() and read(marker)==entry,
              'unregistered or cyclic scorer owner')
        visited.add(digest)
        edge=registry/('after-'+digest+'.json')
        if not edge.is_file():
            return owner
        check(edge==edge.resolve(), 'redirected scorer successor')
        next_entry=read(edge)
        successor=Path(next_entry['owner'])
        new, actual=verified(successor,next_entry['config'])
        check(next_entry==actual and new.get('retry_anchor_owner')==str(owner)
              and new['finite_stream']==spec['finite_stream'], 'foreign scorer successor')
        owner, entry=successor, next_entry


def yielded_recovery(owner,bundle):
    """Build the existing recovery binding from the previous owner's clean yield."""
    owner=Path(owner)
    check(owner.is_absolute() and owner==owner.resolve() and owner.parent==bundle.parent
          and owner!=bundle,'foreign policy boundary worker')
    end=owner/'hot/resident/END.json'
    check(end==end.resolve() and end.is_file(),'policy boundary worker has not yielded')
    receipt=read(end)
    n=receipt['sequence'];step=receipt['clock']['successful_optimizer_steps']
    check(receipt['schema']=='finite-boundary-yield-v1'
          and receipt['status']=='waiting_for_policy_boundary' and type(n) is int and n>=0
          and type(step) is int and step>0, 'expected a clean committed policy boundary')
    area=end.parent/'results'/f'{n:06d}'
    closed=area/'CLOSED.json';cp=area/f'step-{step}';commit=cp/'COMMITTED.json'
    check(all(p==p.resolve() and p.is_file() for p in (closed,commit)),
          'missing or redirected policy boundary checkpoint')
    def sha(path):
        with path.open('rb') as stream:
            return hashlib.file_digest(stream,'sha256').hexdigest()
    checkpoint=dict(path=str(commit),sha256=sha(commit),bytes=commit.stat().st_size)
    body=closed.read_bytes()
    check(receipt['recovery']==checkpoint==json.loads(body)['checkpoint'],
          'policy boundary checkpoint differs from the committed receipt')
    return dict(restore_checkpoint=dict(directory=str(cp),sha256=checkpoint['sha256']),
                restore_command=dict(owner=str(owner),sequence=n,
                                     closure_sha256=hashlib.sha256(body).hexdigest()),
                prior_step=step)


def claim(spec,bundle,guard,config_sha):
    from package_flow import mkdir
    check(bundle==bundle.resolve() and not (bundle/'hot').exists(),'output already claimed')
    # One initial consumer per logical run/stream/generation, even across a different bundle
    # name. Each exited owner can name at most one successor. Repeated identical staging
    # after a pre-container failure can reuse its own claim, never somebody else's.
    f=spec['finite_stream'];ref=f['generation_ref'];gp=bundle/Path(ref['path']).name
    raw=gp.read_bytes();check(hashlib.sha256(raw).hexdigest()==ref['sha256'],'generation changed before claim')
    gen=json.loads(raw)
    if 'anchor_score_only' in f:
        series=anchor_owner_series(gen,f['anchor_score_only'])
    else:
        series=identity([gen['run'],gen['stream'],gen['generation']])
    path=bundle.parent/'.finite-owners'/series
    check(path==path.resolve(),'redirected owner registry')
    mkdir(path)
    prev = None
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
        cp=validate_restore(spec,bundle,flow,contract,settings)
        prev=verify_owner(spec,bundle,guard,validated=(flow,contract,settings,cp))
    elif 'retry_initial_owner' in spec:
        prev=verify_initial_retry(spec,bundle,guard)
    elif 'retry_anchor_owner' in spec:
        prev=verify_anchor_retry(spec,bundle,guard)
    if prev is not None:
        parent_config=hashlib.sha256((prev/'TRAIN.local.json').read_bytes()).hexdigest()
        parent_claim=read(path/(parent_config+'.json'))
        check(parent_claim==dict(owner=str(prev),config=parent_config,generation=ref['sha256']),
              'unregistered predecessor')
        edge=path/('after-'+parent_config+'.json')
    else:edge=path/'FIRST.json'
    entry=dict(owner=str(bundle),config=config_sha,generation=ref['sha256'])
    put(edge,entry)
    put(path/(config_sha+'.json'),entry)
