"""Fixed CPU roles on the original capture roster. Only the archive role publishes READY."""
import argparse
import fcntl
import json
import os
import time
from pathlib import Path
from contextlib import contextmanager
from finite_groups import identity
from native_package_stream import NativeProducer
from package_flow import Flow,archive_headroom,put,read
from package_read_access import reader_access
from reward_kernel import check


def pinned(ref):
    import hashlib
    p=Path(ref['path'])
    check(p.is_absolute() and p==p.resolve(),'noncanonical input')
    raw=p.read_bytes()
    check(hashlib.sha256(raw).hexdigest()==ref['sha256'] and len(raw)==ref['bytes'],'stale input')
    return json.loads(raw)


def require_local(root,budget):
    from capture_protocol import local_storage
    check(root==root.resolve() and root.is_dir() and type(budget) is int and budget>=0,'invalid hot root/budget')
    local_storage(root,budget)


@contextmanager
def guard(path):
    # Files are pre-provisioned by the deployment; never invent a new lease if a binding is missing.
    check(path==path.resolve() and path.is_file(),'missing role guard')
    with path.open('rb') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        yield


def drive(count,visit,*,poll,idle,deadline,before_sweep=None):
    """Each ready slot is made visible immediately. A missing predecessor does not block sealing."""
    check(count>0 and 0<poll<=idle and deadline>time.time(),'invalid owner lifetime')
    pending=list(range(count));last=time.monotonic()
    while pending:
        check(time.time()<deadline and time.monotonic()-last<idle,'owner timeout; sealed work retained')
        if before_sweep is not None:before_sweep(pending)
        waiting=[]
        for n in pending:
            check(time.time()<deadline and time.monotonic()-last<idle,'owner timeout; sealed work retained')
            if visit(n) is None:waiting.append(n)
            else:last=time.monotonic()
        pending=waiting
        if pending:time.sleep(min(poll,max(0,deadline-time.time())))


def publish_next(c,old,dest,read_ref=pinned,*,authorize=None):
    """Only the independently admitted archive role writes the transition outbox."""
    from finite_transition import advance
    q=c['next_generation']
    decision=read_ref(q['decision_ref'])
    if decision['status']=='hold':
        evidence=read_ref(decision['evidence_ref'])
        from finite_decision import decide
        pub=read_ref(q['candidate_publication_ref'])
        check(q['candidate_publication_ref']['path']==str(Path(pub['checkpoint_ref']['path']).parent.parent/
              'candidate/POLICY-CANDIDATE.json') and evidence['generation_ref']==c['generation_ref']
              and decide(pub,evidence,read_ref)=={k:v for k,v in decision.items() if k!='evidence_ref'},'unbound hold decision')
        return put(dest/old.key/'NEXT.json',dict(schema='archived-held-generation-v1',parent=old.key,
                   checkpoint=pub['checkpoint_ref']['sha256'],decision_ref=q['decision_ref']),authorize=authorize)
    policy=read_ref(q['applied_policy_ref']);pub=read_ref(policy['publication_ref'])
    ck=read_ref(pub['checkpoint_ref'])
    ep=read_ref(q['endpoints_ref']); act=read_ref(pub['continuous_activation_ref'])
    new=read_ref(q['generation_ref'])
    lanes=sorted(old.g['registered_lanes'])
    check(decision['status']=='accepted' and decision['generation']==old.key
          and decision['candidate']==pub['artifact_version']==policy['version']==ep['policy_version']
          and pub['status']=='published_for_fresh_sampling' and pub['checkpoint_ref']==act['checkpoint_ref']
          and pub['finite_decision_ref']==q['decision_ref']
          and policy['asset_manifest_ref']==ep['asset_manifest_ref'] and policy['thinking'] is ep['thinking'] is False
          and ep['model']==policy['model'] and ep['fixture'] is False and ep['passed'] is True
          and sorted(act['lanes'])==sorted(ep['lanes'])==lanes and policy['assets']==pub['assets']
          and new['anchor']==q['applied_policy_ref']['sha256'],'fitted decision and endpoint receipts differ')
    evidence=read_ref(decision['evidence_ref'])
    parent=read_ref(evidence['parent_policy_ref'])
    check(evidence['parent_policy_ref']['sha256']==old.g['anchor'] and
          evidence['generation_ref']['sha256']==c['generation_ref']['sha256']
          and read_ref(evidence['fitted_scores_ref'])['checkpoint_sha256']==pub['checkpoint_ref']['sha256'],
          'wrong fitted evidence or release parent')
    for lane in lanes:
        lr=read_ref(act['lanes'][lane]); actual=read_ref(lr['activation_ref']);cache=read_ref(lr['cache_ref'])
        previous=read_ref(lr['previous_activation_ref']);sw=read_ref(lr['switch_ref'])
        endpoint_lane=read_ref(ep['lanes'][lane])
        check(lr['lane']==lane and lr['activation_depth']>0 and endpoint_lane['activation_ref']==lr['activation_ref']
              and actual['policy_version']==policy['version'] and actual['weights_ref']['sha256']==pub['assets'][0]['sha256']
              and previous['policy_version']==parent['version'] and previous['service_identity']==actual['service_identity']
              and cache['kv_cache'] is cache['prefix_cache'] is cache['reset_succeeded'] is True and
              cache['policy_ref']==actual['policy_ref'] and sw['old_removed_from_engine'] is True and sw['cache_reset'] is True
              and sw['activation_ref']['sha256']==lr['activation_ref']['sha256'],'missing real hot-switch or cache receipt')
    check(all(s['endpoint_witness']==q['endpoints_ref']['sha256'] for s in new['capture_sources'].values()),
          'new capture bound to a different serving network')
    msg=dict(schema='archived-applied-generation-v1',parent=old.key,active=new['anchor'],lanes=lanes,
             checkpoint=pub['checkpoint_ref']['sha256'],generation=new,tail=q['tail'],
             applied_policy_ref=q['applied_policy_ref'],decision_ref=q['decision_ref'],endpoints_ref=q['endpoints_ref'])
    advance(old,ck['clock'],ck['contract'],pub['checkpoint_ref'],msg,read_ref(c['settings_ref']))
    return put(dest/old.key/'NEXT.json',msg,authorize=authorize)


def main(config,role,*,site=None,reconcile_reader_uid=None):
    started = time.monotonic()
    provenance=None
    experiment={}
    if site is None:
        c=read(config)
    else:
        from multimodal_jev.local_config import load_config
        c,provenance=load_config(config,site)
    if c['schema']=='finite-experiment-v1':
        experiment=c
        if role=='producer':
            from compile_fresh_generation import register
            register(c,provenance,wait_for_prepare=True)
        from stage_finite_actor import sha
        plan=c['producer_plan'];c=dict(c['roles']);root=Path(plan['output_root'] if role=='producer' else c['registration_root'])
        check(root.is_absolute() and root==root.resolve(),'invalid local mirror of original registration')
        if role!='producer' and 'closed_pull' in c['archive']:
            dest=Path(c['archive']['archive_root'])
            archive_headroom(dest if dest.is_dir() else dest.parent,c['archive']['archive_workload_bytes'],
                             min_free_bytes=c.get('archive_min_free_bytes'))
            from finite_closed_pull import ensure_registration
            ensure_registration(experiment,provenance,root)
        def member(name):
            path=root/name
            check(path==path.resolve() and path.is_file(),'missing or redirected original registration')
            return dict(path=str(path),sha256=sha(path),bytes=path.stat().st_size)
        c['generation_ref']=member('GENERATION.json');c['bindings_ref']=member('SOURCE-BINDINGS.json')
        g=pinned(c['generation_ref']);registration=pinned(member('REGISTERED.json'))
        check(registration['plan']==identity(plan) and registration['generation']==identity(g)
              and (provenance is None or registration['provenance']==provenance)
              and g['source_digest']==identity(pinned(c['bindings_ref'])),'role registration differs from original capture')
    check(c['schema']=='native-package-roles-v1','wrong role config')
    check(reconcile_reader_uid is None or (role=='archive' and c['archive'].get('reader_uid') in
          (None,reconcile_reader_uid)), 'reader reconciliation must use the original archive role')
    g=pinned(c['generation_ref']);flow=Flow(g);cfg=c['archive' if role=='transition' else role];hot=Path(cfg['hot'])
    check(g.get('purpose')=='fresh_generation' and g.get('capture_sources') and
          'source_inventory_sha256' not in g,'historical replay cannot publish a fresh READY')
    boot=Path('/proc/sys/kernel/random/boot_id').read_text().strip()
    check(boot==cfg['boot_id'] and flow.g['fence']==cfg['fence'] and cfg['role_id']==g['publisher'],
          'wrong owner boot, publisher or fence')
    require_local(hot,cfg['budget_bytes'])
    authorize=reader_access(cfg.get('reader_uid'))
    before_sweep=None
    with guard(Path(cfg['guard'])):
        if role=='producer':
            profile=pinned(c['profile_ref']);obj=pinned(c['objective_ref']);bindings=pinned(c['bindings_ref'])
            if g.get('supply')=='teacher_forced':
                from pg_producer import TeacherForcedProducer
                check(g['producer_boot']==boot,'teacher-forced package owner boot changed')
                scoring_boot = None
                if experiment.get('anchor_handoff'):
                    scoring_boot = experiment['anchor_scorer']['deployment']['boot_id']
                owner=TeacherForcedProducer(flow,bindings,profile,obj,cfg['teacher_forced_score_root'],pinned,
                                            authorize=authorize,scoring_boot=scoring_boot)
            else:
                from package_inputs import configured_processor
                r={k:Path(v) for k,v in cfg['capture_roots'].items()}
                check(all(p==p.resolve() and p.is_dir() for p in r.values()),'unbound native capture root')
                check(set(r)=={x['source'] for x in bindings.values()},'unused capture root')
                for name, path in r.items():
                    source=g['capture_sources'][name]
                    check(source['boot_id']==boot==read(path/'RUN-BOOT.json')['boot_id'] and
                          source['run_id']==read(path/'SELECTED.json')['version'],
                          'package owner and native capture must share the registered boot and run')
                owner=NativeProducer(flow,bindings,r,profile,obj,configured_processor(cfg['model_processor']),authorize=authorize)
            # Bind the dataset-side fence to this physical source, not to an event from a queue.
            meta=dict(generation=flow.key,source_boot=boot,fence=g['fence'],publisher=g['publisher'])
            put(hot/flow.key/'PRODUCER.json',meta,authorize=authorize)
            ready_at = time.monotonic()
            sealed_recordings = set()
            sealing_seconds = 0.
            def visit(n):
                nonlocal sealing_seconds
                require_local(hot,cfg['budget_bytes'])
                existing = flow.index(hot,'sealed',n).exists()
                before = time.monotonic()
                manifest = owner.seal_if_ready(hot,n)
                if manifest is not None and not existing:
                    elapsed = time.monotonic() - before
                    recordings = {member['recording'] for member in flow.slot(n)}
                    sealed_recordings.update(recordings)
                    sealing_seconds += elapsed
                    print(json.dumps(dict(role=role,generation=flow.key,package=n,
                        recordings=len(recordings),recordings_sealed_this_run=len(sealed_recordings),
                        elapsed_seconds=time.monotonic()-started,sealing_seconds=elapsed)),flush=True)
                return manifest
        elif role in ('archive','transition'):
            from checkpoint_archive import primitives
            dest=Path(cfg['archive_root'])
            client=pinned(cfg['client_ref'])
            check(dest==dest.resolve()==Path(client['root'])/'archives/finite-packages' and dest.parent.is_dir(),
                  'archive destination differs from admitted root')
            check(('closed_pull' in cfg)!=('readonly_closed_source' in cfg),'select one read-only source transport')
            producer=dict(generation=flow.key,source_boot=c['producer']['boot_id'],fence=g['fence'],publisher=g['publisher'])
            check(producer['source_boot']!=boot and
                  {s['boot_id'] for s in g['capture_sources'].values()}=={producer['source_boot']},
                  'source boot differs from registered capture or matches archive client')
            def room(path,incoming):
                archive_headroom(path,incoming,min_free_bytes=c.get('archive_min_free_bytes'))
            room(dest if dest.is_dir() else dest.parent,cfg.get('archive_workload_bytes',0))
            writer=primitives(client,hot)
            if 'closed_pull' in cfg:
                from finite_closed_pull import ClosedPull
                pull=ClosedPull(cfg['closed_pull'],producer,flow)
                check(pull.root==c['producer']['hot'],'closed pull points to a different producer root')
                index={}
                def before_sweep(ordinals):
                    index.clear();missing=[]
                    for n in ordinals:
                        ready=flow.index(dest,'ready',n)
                        if ready.is_file():index[n]=read(ready)
                        else:missing.append(n)
                    index.update(pull.index(missing))
                def manifest_at(n):return index.get(n)
                open_source=pull.open
            else:
                from multimodal_jev.local_runtime_storage import mount_for
                source=Path(cfg['readonly_closed_source'])
                check(source==source.resolve() and not dest.is_relative_to(source) and
                      'ro' in mount_for(source,Path('/proc/self/mountinfo').read_text())['options'].split(','),
                      'archive requires a read-only source mount')
                check(pinned(c['producer_identity_ref'])==read(source/flow.key/'PRODUCER.json')==producer,
                      'source closure owner or generation differs')
                def manifest_at(n):
                    path=flow.index(source,'sealed',n)
                    return read(path) if path.exists() else None
                def open_source(n,m):return (source/'payload'/m['content']).open('rb')
            if not dest.is_dir():writer['mkdir'](dest)
            room(dest,0)
            if reconcile_reader_uid is not None:
                # Repair access only for this registered generation. Preserve
                # all bytes, the original registration and its provenance.
                repaired=reader_access(reconcile_reader_uid,reconcile=True)
                for n in range(len(g['slots'])):
                    ready=flow.index(dest,'ready',n)
                    if not ready.is_file():
                        continue
                    m=read(ready)
                    flow.archive(dest,n,m,lambda:None,admit_writer=lambda:None)
                    if not flow.retired(dest,n,m):
                        repaired(flow.archive_payload(dest,n,m))
                    repaired(flow.archive_proof(dest,n,m))
                    repaired(ready)
                put(hot/flow.key/'ARCHIVE-READER.json',dict(generation=flow.key,
                    reader_uid=reconcile_reader_uid, archive_boot=boot))
            bound=hot/flow.key/'ARCHIVE-READER.json'
            if bound.exists():
                rec=read(bound)
                check(rec==dict(generation=flow.key,reader_uid=rec['reader_uid'],archive_boot=boot)
                      and cfg.get('reader_uid') in (None,rec['reader_uid']), 'wrong archive reader binding')
                authorize=reader_access(rec['reader_uid'])
            if role=='transition':
                publish_next(c,flow,dest,authorize=authorize)
                return
            def visit(n):
                m=manifest_at(n)
                if m is None:return None
                flow._check_manifest(m,n)
                if not flow.index(dest,'ready',n).exists():
                    room(dest,m['bytes'])
                return flow.archive(dest,n,m,lambda:open_source(n,m),admit_writer=lambda:None,authorize=authorize)
        else:raise ValueError('unknown owner role')
        drive(len(g['slots']),visit,poll=cfg['poll_seconds'],idle=cfg['idle_seconds'],deadline=cfg['deadline_epoch'],before_sweep=before_sweep)
        summary = dict(generation=flow.key,role=role,completed_packages=len(g['slots']))
        if role=='producer':
            elapsed = time.monotonic()-started
            summary.update(recordings_sealed_this_run=len(sealed_recordings),
                           registration_and_processor_seconds=ready_at-started,
                           sealing_seconds=sealing_seconds,elapsed_seconds=elapsed,
                           recordings_per_second=len(sealed_recordings)/elapsed)
        print(json.dumps(summary),flush=True)

if __name__=='__main__':
    import sys

    p=argparse.ArgumentParser();p.add_argument('--config',type=Path,required=True);p.add_argument('--site',type=Path)
    p.add_argument('--reconcile-reader-uid',type=int)
    p.add_argument('role',choices=['producer','archive','transition'])
    a=p.parse_args()
    if a.role in ('archive', 'transition'):
        # This role runs from the independent client's sealed release.
        # Resolve its sibling implementation before any runtime imports.
        implementation = Path(__file__).resolve().parent.parent / 'implementation'
        if (implementation / 'checkpoint_archive.py').is_file():
            sys.path.insert(0, str(implementation))
    main(a.config,a.role,site=a.site,reconcile_reader_uid=a.reconcile_reader_uid)
