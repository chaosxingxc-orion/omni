"""Connect the original sampled capture to an already running TP4 provider."""
from contextlib import contextmanager, ExitStack
import copy
import json
import os
from pathlib import Path
import sys
import time

from dependencies import ROOT, require
from run_package import pin, read, write


@contextmanager
def provider_modules():
    directory = ROOT/'collection-dispatch-integration/production-pipeline-next-version-v1'
    names = ('base', 'bootstrap', 'provider', 'lease_runtime', 'ready_mode',
             'remote_assets', 'sources', 'frozen_read')
    saved = {name: sys.modules.pop(name, None) for name in names}
    paths = sys.path[:]
    try:
        sys.path.insert(0, str(directory))
        import lease_runtime
        import provider
        import ready_mode
        import base
        original_tunnel = provider.tunnel

        def tunnel(request, root):
            # Match the lease transport without changing an existing lease ref
            # or the provider module used by the sealed DATA program.
            remote = request['remote_provider_guard']
            ssh = remote['ssh']
            executable = ('/usr/bin/ssh' if os.environ.get('SAEA_ENV_SCOPE') == 'container'
                          else ssh.get('executable', 'ssh'))
            bound = dict(remote, ssh=dict(ssh, executable=executable))
            return original_tunnel(dict(request, remote_provider_guard=bound), root)

        provider.tunnel = tunnel
        yield lease_runtime, provider, ready_mode, base
    finally:
        sys.path[:] = paths
        for name, module in saved.items():
            sys.modules.pop(name, None)
            if module is not None:
                sys.modules[name] = module


def lane_providers(config, spec, primary):
    refs = spec.get('provider_refs')
    rows = {primary['lane']: primary} if refs is None else {name: read(ref) for name,ref in refs.items()}
    lanes = spec.get('timeshared_lanes',config['formal_actor']['rollout_lanes'])
    require(lanes and len(lanes) <= 2 and len(lanes) == len(set(lanes))
            and set(rows) == set(lanes) and rows.get(primary['lane']) == primary,
            'resident lanes must include the primary DATA provider exactly once')
    occupied=set()
    for name,p in rows.items():
        devices=p['devices']
        require(p['schema']=='existing-tp4-provider-v2' and name==p['lane'] and
                len(devices)==len(set(devices))==4 and all(type(n) is int and n>=0 for n in devices)
                and not occupied.intersection(devices)
                and read(read(p['initial_lane_ref'])['activation_ref'])['service_identity']['physical_devices']==devices
                and p['host']==primary['host'] and p['guard_path']==primary['guard_path'],
                'provider differs from actual placement or shares devices')
        occupied.update(devices)
    for key in ('local_port','remote_port'):
        require(len({p[key] for p in rows.values()}) == len(rows), 'duplicate resident '+key)
    return {k:rows[k] for k in lanes}


def startup_placement(config):
    # A committed successor does not have a live service until qualify()
    # runs under the iteration lock. Validate its placement, not a stale owner.
    if os.environ.get('OMNI_TIMESHARED_ROLLOUT_REF'):
        from timeshared_rollout import deployment
        plan=deployment(config)
        require(config['formal_rollout']['schema']=='omni-formal-resident-rollout-v1'
                and plan['lane'] in config['formal_actor']['rollout_lanes'],
                'time-sharing deployment is outside the original topology')
    else:
        require(settings(config) is not None,'strict actor requires resident rollout placement')


def settings(config):
    spec = config.get('formal_rollout')
    if spec is None:
        return None
    if os.environ.get('OMNI_TIMESHARED_ROLLOUT_REF'):
        from timeshared_rollout import deployment,binding
        plan=deployment(config);bound=binding(config,plan);lane=plan['lane']
        spec=dict(spec,provider_refs={lane:bound['provider']},timeshared_lanes=[lane],
                  timeshared_proof=bound['proof'],ssh=dict(spec['ssh'],target=plan['host']))
    elif os.environ.get('OMNI_FORMAL_RESUME_REF'):
        from formal_resume import active
        binding = active(config)
        if binding:
            spec = dict(spec, provider_refs=binding['providers'])
    from program_placement import resident_provider
    provider = resident_provider(config)
    require(spec['schema'] == 'omni-formal-resident-rollout-v1'
            and provider
            and 0 < spec['safety_seconds'] <= 5
            and type(spec['episode_concurrency']) is int and spec['episode_concurrency'] > 0
            and type(spec['drain_timeout_seconds']) is int and spec['drain_timeout_seconds'] > 0,
            'formal rollout requires its configured resident TP4 lane and lease limits')
    require(spec['ssh']['target'] == provider['host'], 'formal rollout SSH route differs from provider')
    providers=lane_providers(config, spec, provider)
    require(providers, 'formal rollout requires an authenticated lane')
    lane_limits(spec, providers)
    return spec, provider


def lane_limits(spec, providers):
    limits = spec.get('lane_episode_concurrency')
    if limits is None:
        return dict.fromkeys(providers, spec['episode_concurrency'])
    require(set(limits) == set(providers) and all(type(n) is int and n > 0 for n in limits.values())
            and sum(limits.values()) == spec['episode_concurrency'], 'different formal rollout lane limits')
    return dict(limits)


def endpoint(config, request, root):
    """Build a witness from the exact active artifact and independently reviewed parity."""
    spec, provider = settings(config)
    providers = lane_providers(config, spec, provider)
    policy = read(request['policy_ref'])
    pub = read(policy.get('admission_ref') or policy['publication_ref'])
    if spec.get('continuous_training'):
        from continuous_policy import verify
        evidence=read(pub['continuous_activation_ref'])
        require(evidence['precision_lock_ref']==spec['continuous_training']['precision_lock_ref']
                and set(verify(pub,pub['continuous_activation_ref']))==set(providers),'unexpected continuous endpoints')
        witness=write(root/'ENDPOINTS.json',dict(schema='continuous-training-endpoints-v1',fixture=False,passed=True,
            policy_version=pub['artifact_version'],model=policy['model'],thinking=False,asset_manifest_ref=policy['asset_manifest_ref'],
            profile_ref=evidence['profile_ref'],lanes=evidence['lanes']))
        return dict(witness_ref=witness)
    from bounded_tp4 import validate_routes
    evidence = read(pub['bounded_tp4_ref'])
    proofs = evidence.get('lane_proofs') or {evidence['lane']:pub['bounded_tp4_ref']}
    require(set(proofs)==set(providers), 'every formal lane requires an individual numeric verdict')
    lanes = {}
    for name,p in providers.items():
        proof=read(proofs[name])
        require(proof['schema']=='omni-p-verified-replayed-tp4-v1' and proof['lane']==name
                and proof['profile_ref']==evidence['profile_ref'], 'crossed formal proof')
        lane={key:proof[key] for key in ('lane','activation_ref','precision_ref','cache_ref','response_ref')}
        lane['activation_depth']=proof.get('activation_depth',0)
        if lane['activation_depth']==0 and p.get('initial_lane_ref'):
            live=read(p['initial_lane_ref']);ready=read(p['service_ready'])
            require(live['lane']==name and live.get('activation_depth',0)==0
                    and all(live[key]==ready['local_receipts'][item] for key,item in
                        [('activation_ref','ACTIVATION.json'),('precision_ref','PRECISION.json'),('cache_ref','CACHE-POLICY.json')])
                    and ready['adapter_sha256']==read(live['activation_ref'])['weights_ref']['sha256'],
                    'restarted provider does not match observed startup receipts')
            lane=live
        lanes[name]=write(root/name/'LANE.json',lane)
    witness = write(root/'ENDPOINTS.json', dict(schema='omni-bounded-tp4-endpoints-v1',
        policy_version=pub['artifact_version'],model=policy['model'],thinking=False,fixture=False,passed=True,
        asset_manifest_ref=policy['asset_manifest_ref'],profile_ref=evidence['profile_ref'],lanes=lanes))
    validate_routes(pub,witness,read(evidence['profile_ref']),sampled=True)
    return dict(witness_ref=witness)


def qualify(config, state, root, guard):
    """Use the initial sealed proof or the configured, isolated update verifier."""
    from publication import promote, verify_bounded
    if config['formal_rollout'].get('continuous_training'):
        from continuous_policy import activate
        require(not os.environ.get('OMNI_TIMESHARED_ROLLOUT_REF'), 'cannot time-share resident training')
        spec,provider=settings(config)
        grant=read(json.loads(os.environ['OMNI_ROLLOUT_HOST_GRANT_REF']))
        require(grant['iteration_ref']==pin(config['_path']) and provider['host'] in grant['hosts'],
                'resident rollout not within current grant')
        switched=config.get('_provider_switch')
        if switched and state['resume_ref']==config['_replacement_checkpoint']:
            root=Path(config['_session_root']).parent/'qualification'
            promoted=switched['policy_ref']
            from continuous_policy import verify
            pub=read(read(promoted)['publication_ref'])
            require(pub['checkpoint_ref']==state['resume_ref'] and pub['continuous_activation_ref']==switched['evidence_ref']
                    and set(verify(pub,switched['evidence_ref']))==set(spec['provider_refs']), 'different switched checkpoint')
        else:
            promoted=activate(config,state,root)
        source=copy.deepcopy(read(state['input_ref']))
        require(source['policy']['current_ref']==state['policy_ref'],'updated rollout input drift')
        source['policy']['current_ref']=promoted
        if 'continuation' in source:source['continuation']['publication_ref']=read(promoted)['publication_ref']
        else:require(read(promoted)['kind']=='branch_initial' and source['branch_initial_ref']==state['branch_initial_ref'],
                     'missing checkpoint continuation')
        state['input_ref']=write(root/'QUALIFIED-INPUT.json',source)
        return promoted
    if os.environ.get('OMNI_TIMESHARED_ROLLOUT_REF'):
        from timeshared_rollout import ensure_endpoint
        ensure_endpoint(config,state)
    spec, provider = settings(config)
    grant=os.environ.get('OMNI_ROLLOUT_HOST_GRANT_REF')
    if grant:
        allowed=read(json.loads(grant))
        require(allowed['iteration_ref']==pin(config['_path']) and
                provider['host'] in allowed['hosts'],'rollout provider is outside the current host grant')
    policy_ref = state['policy_ref']
    policy = read(policy_ref)
    pub = read(policy['publication_ref'])
    if pub.get('bounded_tp4_ref'):
        proof = read(pub['bounded_tp4_ref'])
        if ((proof.get('schema') == 'omni-p-verified-replayed-tp4-v1' and list(lane_providers(config,spec,provider))==[proof['lane']])
                or (proof.get('schema')=='individually-verified-tp4-lanes-v1' and set(proof['lane_proofs'])==set(config['formal_actor']['rollout_lanes']))):
            verify_bounded(pub, pub['bounded_tp4_ref'])
            return policy_ref
    root.mkdir(parents=True, exist_ok=True)
    if 'timeshared_proof' in spec:
        ref=pin(spec['timeshared_proof'])
        require(read(ref)['checkpoint_ref']==state['resume_ref'],'time-sharing checkpoint changed')
        checked=verify_bounded(pub,ref)
        from bounded_tp4 import endpoint as verify_owner
        verify_owner(checked,provider['initial_lane_ref'],pub['artifact_version'])
    elif state['resume_ref'] == config['initial_resume_ref']:
        ref = pin(spec['initial_parity_ref'])
        from bounded_tp4 import endpoint as verify_owner
        checked=verify_bounded(pub,ref)
        providers=lane_providers(config,spec,provider)
        if set(checked['states']) < set(providers):
            from formal_parity import prove_owners
            from dependencies import load, local_path
            plan=spec['updated_parity']
            reviewer_ref=pin(plan['reviewer_ref'])
            reviewer=load(local_path(reviewer_ref['path']),'formal_initial_reviewer')
            measurer=load(local_path(pin(plan['measurement_module_ref'])['path']),'formal_initial_http')
            ref=prove_owners(config,state,root/'initial',guard,plan,measurer,reviewer_ref,reviewer,retained=ref)
            checked=verify_bounded(pub,ref)
        require(set(checked['states'])==set(providers),'initial proof missing a configured lane')
        for name,p in providers.items():
            ready=read(p['service_ready']);live=read(p['initial_lane_ref'])
            require(live['activation_ref']==ready['local_receipts']['ACTIVATION.json'],
                    'initial numeric proof lacks current live owner')
            verify_owner(checked,p['initial_lane_ref'],pub['artifact_version'])
    else:
        from formal_parity import updated_parity
        ref = updated_parity(config, state, root, guard)
    promoted = promote(policy_ref, ref, None, root/'promoted', bounded_tp4=True)
    source = copy.deepcopy(read(state['input_ref']))
    require(source['policy']['current_ref'] == policy_ref, 'qualification input policy differs')
    source['policy']['current_ref'] = promoted
    source['continuation']['publication_ref'] = read(promoted)['publication_ref']
    state['input_ref'] = write(root/'QUALIFIED-INPUT.json', source)
    return promoted


def idle(url, timeout):
    from urllib.request import ProxyHandler, build_opener
    end = time.monotonic() + timeout
    opener = build_opener(ProxyHandler({}))
    while time.monotonic() < end:
        with opener.open(url+'/metrics', timeout=min(10, max(1, end-time.monotonic()))) as response:
            rows = response.read().decode().splitlines()
        totals = [[float(row.split()[1]) for row in rows if
                   row.startswith('vllm:num_requests_'+key+'{')] for key in ('running','waiting')]
        require(all(totals), 'resident TP4 metrics do not expose queue state')
        if all(sum(values) == 0 for values in totals):
            return
        time.sleep(min(1, max(0, end-time.monotonic())))
    raise ValueError('resident TP4 did not drain within the configured timeout')


def lease_plan(config, provider, fence, owner, binding, *, same_host=False):
    spec, _ = settings(config)
    service = read(provider['service_config'])
    ready = read(provider['service_ready'])
    mode = read(config['program_template_ref'])
    (fence/'activation').mkdir(parents=True, exist_ok=True)
    remote_seed = dict(path=provider['guard_path'], host=provider['host'], ssh=spec['ssh'],
                       hot_root=str(Path(provider['remote_hot_parent'])/owner))
    if same_host:
        # Use the original local guard program; it probes the same held inode.
        remote_seed['transport']='local_cpu_control'
    seed = dict(remote_provider_guard=remote_seed, storage=mode['storage'],
                authority=dict(run_id=owner))
    with provider_modules() as (_, _, ready_mode, _):
        remote = ready_mode.guard_config(seed, fence)
    if same_host:
        from storage import GIB, storage
        resource = read(remote['config'])
        storage.check_paths({'provider_hot': Path(resource['hot_root']),
                             'provider_guard': Path(resource['guard_path'])},
                            min_free_bytes=20*GIB+resource['workload_budget_bytes'])
    write(fence/'activation/CONFIG.json', dict(authority=seed['authority'], **binding))
    return remote, ready, service


def acquire(fence, remote, provider, ready, service):
    prior = fence/'REMOTE-LEASE.json'
    with provider_modules() as (lease, data_provider, _, _):
        if prior.exists():
            old = read(prior)
            observed = lease.probe(remote)
            require(old['remote'] == remote and all(old['state'][key] == observed[key] for key in
                ('owner','pid','start_ticks','boot','guard_inode','guard_device')),
                'cannot adopt a different resident TP4 lease')
        else:
            physical = data_provider.preflight(dict(provider=provider, remote_provider_guard=remote))
            require(physical['container'] == ready['container_id']
                    and physical['boot'] == service['host_boot_id'], 'resident provider preflight drift')
            intent = fence/'ACQUIRE-INTENT.json'
            require(not intent.exists(), 'reconcile the original unreturned lease acquisition')
            write(intent, dict(remote=remote, activation=pin(fence/'activation/CONFIG.json')))
            lease.acquire(remote, fence)


def release(fence, remote, service, evidence, timeout):
    with provider_modules() as (lease, _, _, _):
        cfg = read(remote['config'])
        def live_state():
            return json.loads(lease.command(remote, ['cat', cfg['lease_state']],
                                            capture_output=True, text=True).stdout)
        state = live_state()
        if state['status'] == 'held':
            observed = lease.probe(remote)
            require(observed['pid'] == read(fence/'REMOTE-LEASE.json')['state']['pid']
                    and observed['boot'] == service['host_boot_id'], 'release owner differs')
            lease.release(remote, evidence)
            end = time.monotonic() + timeout
            while state['status'] == 'held' and time.monotonic() < end:
                time.sleep(1)
                state = live_state()
        require(state['status'] == 'released' and state['owner'] == cfg['owner']
                and state['terminal'] == dict(evidence, owner=cfg['owner']),
                'resident release remains unresolved')
        return state


def close_tunnel(tunnel):
    if tunnel.poll() is None:
        tunnel.terminate()
        tunnel.wait(timeout=15)


def collect_lane(source_ref, cohort, lane, prepare_ahead=False, active_fence=None):
    import subprocess
    import traceback

    try:
        from capture_stage import bounded
        bounded(source_ref, cohort, 'lane', lane=lane, prepare_ahead=prepare_ahead,
                active_fence=active_fence)
    except Exception as exc:
        # Scoped source modules exist only in this worker. Return plain data
        # so unpickling their exception classes cannot hide the actual fault.
        details = []
        cause = exc
        while cause is not None:
            if isinstance(cause, subprocess.CalledProcessError) and cause.stderr:
                value = cause.stderr
                details.append(value.decode(errors='replace') if isinstance(value, bytes) else value)
            cause = cause.__cause__
        return dict(traceback=traceback.format_exc(), subprocess_stderr=details)
    return None


def collect_lanes(source_ref,cohort,lanes,fence,*,prepare_ahead=False,active_fence=None):
    # Original capture scopes mutate sys.modules. Fork before opening either
    # CaptureLease; both children inherit the controller's closed path map.
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from multiprocessing import get_context
    with ProcessPoolExecutor(len(lanes),mp_context=get_context('fork')) as workers:
        futures={workers.submit(collect_lane,source_ref,cohort,lane,prepare_ahead,active_fence):lane for lane in lanes}
        for task in as_completed(futures):
            lane = futures[task]
            try:
                error = task.result()
                if error is not None:
                    evidence = write(fence/'worker-errors'/str(time.time_ns())/(lane+'.json'), error)
                    if not (fence/'DRAIN').exists():
                        write(fence/'DRAIN', dict(reason='resident lane failed', lane=lane, failure_ref=evidence))
                    raise RuntimeError(f'resident lane {lane} failed; details: '+evidence['path'])
            except BaseException:
                if not (fence/'DRAIN').exists():
                    write(fence/'DRAIN',dict(reason='resident lane failed',lane=lane))
                raise


def rearm_unissued_capture(config, request_ref, request, cohort, fence, lanes):
    """Adopt the same healthy remote lease after a zero-request worker failure."""
    import fcntl
    from iteration import original_controller
    from storage import commit

    lost, drain = (fence/name for name in ('LEASE-LOST.json', 'DRAIN'))
    if not lost.exists() and not drain.exists():
        return
    with ExitStack() as stack:
        guards = [cohort/'COHORT.guard', *(cohort/f'lane-{i}.guard' for i in range(len(lanes))),
                  fence/'lease-admission.guard']
        for path in guards:
            file = stack.enter_context(path.open('ab'))
            fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        latched = read(drain) if drain.exists() else {}
        require(latched.get('reason') in ('LEASE_LOST', 'resident lane failed'),
                'unrelated capture drain requires reconciliation')
        prior = read(fence/'REMOTE-LEASE.json')
        require(read(fence/'activation/CONFIG.json')['request_ref'] == request_ref,
                'capture lease belongs to a different window')
        usage = original_controller().usage(config)
        preparation_files = {'BUSINESS.json', 'LANE.json', 'assets.sqlite', 'assets.sqlite-shm', 'assets.sqlite-wal'}
        require(usage == request['usage_before'] and usage['unknown'] == 0
                and all(path.is_dir() or path.name in preparation_files
                        for path in (cohort/'groups').rglob('*')), 'capture requests require original reconciliation')
        epoch = fence/'LEASE-EPOCH.json'
        prior_epoch = read(epoch)
        prior_rearm = read(prior_epoch['rearm_ref']) if 'rearm_ref' in prior_epoch else None
        loss = None
        if lost.exists():
            loss = read(lost)
            identity = ('pid', 'boot', 'start_ticks', 'guard_inode', 'guard_device', 'owner')
            require(loss['reason'] == 'LEASE_LOST'
                    and loss['expected'] == {k:prior['state'][k] for k in identity},
                    'capture lease loss belongs to a different owner')
        elif not (prior_rearm and prior_rearm['drain'] == latched):
            # A worker can fail after validating its lease but before creating
            # any HTTP intent. Preserve its failure and the original watermark.
            failure = latched.get('failure_ref')
            if failure is None and latched.get('lane') in lanes:
                older = list((fence/'worker-errors').glob('*/'+latched['lane']+'.json'))
                if len(older) == 1 and older[0].stat().st_mtime_ns <= drain.stat().st_mtime_ns:
                    failure = pin(older[0])
            require(latched['reason'] == 'resident lane failed' and latched.get('lane') in lanes
                    and failure and read(failure).get('traceback'), 'unattributed worker failure')
        if loss is not None or prior_rearm is None or prior_rearm['drain'] != latched:
            evidence = write(fence/'lease-generations'/f'rearmed-{time.time_ns()}.json', dict(
                request_ref=request_ref, usage=usage, prior=prior_epoch, loss=loss,
                drain=latched, remote=prior,
                worker_failure_ref=failure if loss is None and latched['reason']=='resident lane failed'
                and not (prior_rearm and prior_rearm['drain'] == latched) else None))
            commit(epoch, dict(rearm_ref=evidence, state=prior['state']), replace=True)
            if lost.exists():
                lost.unlink()
        else:
            # Resume a crash after archiving the loss but before opening admission.
            require(prior_rearm['request_ref'] == request_ref and prior_rearm['usage'] == usage
                    and prior_rearm['remote'] == prior,
                    'incomplete capture rearm differs from the original drain')
        # No previous observer or request can still act: controller, each lane
        # and admission are exclusive and the remote identity was just probed.
        drain.unlink()
        fd = os.open(fence, os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def project_screen_parser(source,spec):
    """Pass the packaged parser selected at assembly to the capture reader."""
    sampling=source['sampling']
    if sampling['scope']!='node':return
    key={'P':'screened_p_parser_member','S1':'screened_s1_parser_refs'}.get(sampling['node'])
    if key:
        require(spec.get(key),'missing configured parser for '+sampling['node'])
        source['capture'][key]=spec[key]


def preparation_root(root, source, session, request_ref, request, config):
    """Retain partial CPU preparation when the same remote lease gets a new local epoch."""
    import fcntl
    from iteration import original_controller
    from session_lease import FIELDS

    if not session:
        return root
    current = source['lease_fence']['owner_ref']
    while (root/'CAPTURE.json').is_file():
        old_ref = pin(root/'CAPTURE.json')
        old = read(old_ref)
        old_owner = old['lease_fence']['owner_ref']
        if old_owner == current:
            break
        cohort = root/'cohort'
        assert_root = dict(source, output_root=str(cohort),
                           lease_fence=dict(source['lease_fence'], root=str(root/'lease'), owner_ref=old_owner))
        # Older CPU snapshots could carry a deliberately read-only authority.
        # Compare against that exact input, never a different live authority.
        initial = read(request['input_ref'])
        initial_authority = initial['authorization']
        if old['authorization'] == initial_authority and initial_authority['model_calls'] is False:
            assert_root['authorization'] = initial_authority
        if old['budget'] == initial['budget'] and 'native_logical_tokens_upper' not in initial['budget']:
            assert_root['budget'] = initial['budget']
        require(old == assert_root, 'preparation changed beyond the local lease epoch')
        now, before = read(current), read(old_owner)
        require(all(before[k] == now[k] for k in ('identity','iteration_ref','boot'))
                and now['identity'] == {k:read(session['root']/'REMOTE-LEASE.json')['state'][k] for k in FIELDS},
                'preparation belongs to a different resource lease')
        # The iteration guard is held; no old cohort or admission writer may
        # be live. RUN-BOOT is committed before any lane is allowed to start.
        with ExitStack() as guards:
            for path in [cohort/'COHORT.guard', *cohort.glob('lane-*.guard')]:
                guard = guards.enter_context(path.open('ab'))
                fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            handoff = root/'CPU-PREPARATION-SUCCESSOR.json'
            fence = root/'lease'
            failure = None
            if fence.exists():
                drain = read(fence/'DRAIN')
                failure = drain.get('failure_ref')
                require(drain['reason']=='resident lane failed' and failure and read(failure)['traceback']
                        and read(fence/'REMOTE-LEASE.json')==read(session['root']/'REMOTE-LEASE.json'),
                        'capture failure is outside the original lease')
            preparation_files = {'BUSINESS.json', 'LANE.json', 'assets.sqlite', 'assets.sqlite-shm', 'assets.sqlite-wal'}
            require((not (cohort/'CAPTURE-LEASE.json').exists() or failure)
                    and not (root/'DRAINED.json').exists()
                    and all(not p.is_symlink() and (p.is_dir() or p.name in preparation_files)
                            for p in (cohort/'groups').rglob('*')), 'started capture requires original reconciliation')
            if handoff.is_file():
                evidence = read(handoff)
                require(evidence['prior_capture'] == old_ref and evidence['request_ref'] == request_ref
                        and evidence['usage'] == request['usage_before'], 'different preparation handoff')
            else:
                session['local'].check_local()
                usage = original_controller().usage(config)
                require(usage['unknown'] == 0 and usage == request['usage_before'],
                        'request usage changed; reconcile original capture')
                write(handoff, dict(request_ref=request_ref, prior_capture=old_ref, usage=usage,
                                    owner_ref=current, remote_lease=pin(session['root']/'REMOTE-LEASE.json'),
                                    failure_ref=failure))
        # Fixed child name means an interruption after receipt creation still
        # selects the same output directory and the same parent mailbox.
        root /= 'cpu-preparation'
    return root


def capture_authority(config, request):
    from datetime import datetime, timezone
    ref = request['authorization_ref']
    require(ref == config['authorization_ref'] and request['registry'] == config['registry']
            and ref == config['registry']['authority_ref'], 'capture authority is outside the original ledger')
    auth = read(ref)
    expiry = datetime.fromisoformat(auth['expires_at'])
    require(auth['model_calls'] is True and expiry > datetime.now(timezone.utc)
            and expiry.timestamp() == config['deadline_epoch'], 'formal capture authority missing or expired')
    return dict(auth, native_training=False)


def capture_budget(config, request, source):
    # CPU capacity profiles size rollout; the iteration owns the optimizer
    # allowance. Bring both together before entering the original CaptureLease.
    from budget_counts import logical_count
    budget = dict(source['budget'])
    native = logical_count(config['stage_budgets']['update']['tokens_upper'])
    native = budget.setdefault('native_logical_tokens_upper', native)
    require(type(native) is int and native >= 0 and
            budget['capture_logical_tokens_upper'] * 3 <= request['budget']['tokens_upper'] and
            budget['max_requests'] <= request['budget']['requests_upper'] and
            budget['total_tokens'] == config['budget']['total_tokens'],
            'capture/optimizer budget differs from the sealed iteration')
    return budget


def bind_rollout_output(source, spec, providers):
    output = spec.get('rollout_output')
    if output is None:
        return
    from prompt_capacity import configure_rollout_output

    contexts = []
    for provider in providers.values():
        args = read(provider['service_config'])['serve_args']
        values = []
        for index, arg in enumerate(args):
            if arg == '--max-model-len':
                values.append(args[index + 1] if index + 1 < len(args) else '')
            elif arg.startswith('--max-model-len='):
                values.append(arg.partition('=')[2])
        require(len(values) == 1 and str(values[0]).isdecimal() and int(values[0]) > 0,
                'active provider must pin one explicit context limit')
        contexts.append(int(values[0]))
    model_config = read(Path(source['native']['model_path'])/'config.json')
    trainer_context = model_config['thinker_config']['text_config']['max_position_embeddings']
    budget, limits, context = configure_rollout_output(
        source['budget'], source['sampling'], output, provider_context=min(contexts),
        window_capacity=spec.get('window_capacity'),
        dynamic_dag=(source['sampling']['scope']=='system'
                     and (spec.get('native_route_evidence') is True or
                          source['capture'].get('native_route_evidence') is True)))
    require(type(trainer_context) is int and context <= trainer_context,
            'rollout context exceeds the training model context')
    transport = read(source['capture']['transport_config_ref'])
    from fresh_adapter import scope
    with scope():
        from cohort_capture import business_scope
        with business_scope():
            from direct_transport import request_timeout
            previous = source['budget'].get('sampled_request_limits')
            if previous is None:
                entry = source['budget']['sampled_request_limit']
                previous = {entry['node']: entry['max_tokens']}
            if any(limit > previous[node] for node, limit in limits.items()):
                require(transport.get('timeout_policy') is not None,
                        'expanded output requires an explicit token-aware HTTP timeout')
            for limit in limits.values():
                request_timeout(transport, dict(max_tokens=limit))
    source['budget'] = budget
    source['prompt_context_limit'] = min(context, source.get('prompt_context_limit') or context)
    require(source['prompt_context_limit'] == context, 'rollout context exceeds the original consumer context')
    source['capture']['completion_tokens_by_node'] = limits


def native_route_output_profile(source, mode):
    from dependencies import load

    protocol = load(ROOT/'rollout-capture-contract/capture.py', 'native_route_output_protocol')
    profile = read(source['capture']['profile_ref'])
    protocol.validate_sampling(profile)
    require(mode in (protocol.SCHEMA_PROMPT, protocol.SCHEMA_USER),
            'configure a native TRAIN DAG D JSON prompt contract')
    profile = dict(profile, output_contract=mode)
    protocol.validate_sampling(profile)
    return profile


def validate_isolated_provider(provider, lane_ref, policy, *, read_ref=read):
    """The provider launcher and its mounted server configuration are distinct."""
    launcher = read_ref(provider['service_config'])
    server_ref = provider.get('isolated_boundary_server_ref')
    require(server_ref is not None, 'candidate requires a pinned server configuration')
    server = read_ref(server_ref)
    overlay = launcher['policy_overlay']
    configured_server = overlay.get('server_source', dict(server_ref,path=overlay['server']))
    activation = read_ref(read_ref(lane_ref)['activation_ref'])
    serving_policy = read_ref(server['policy_ref'])
    require(configured_server==server_ref and Path(overlay['server']).is_absolute()
            and not overlay.get('update_mount')
            and server.get('local_activation',{}).get('bounded_candidate') is True
            and not server.get('continuous_control') and not server.get('update_inbox')
            and server.get('release_kind')=='formal'
            and activation['policy_ref']==server['policy_ref']
            and all(serving_policy[k]==policy[k] for k in ('version','model','thinking'))
            and {Path(a['path']).name:(a['bytes'],a['sha256']) for a in serving_policy['assets']}==
                {Path(a['path']).name:(a['bytes'],a['sha256']) for a in policy['assets']}
            and all(activation['service_identity'].get(k)==v for k,v in server['service_identity'].items()),
            'unpublished candidates need a dedicated evaluation service')


def validate_capture_source(config, source, policy_ref, providers, witness, finite, assigned):
    boundary = source['capture'].get('native_boundary_scope')
    independent = finite and finite.get('admission')=='native_boundary'
    require((boundary is not None)==bool(independent), 'boundary window must use independent capture admission')
    if independent:
        require(not source['native']['enabled'] and boundary in ('D','system') and
                source['prepare_mode']=='native_train_route' and source.get('native_route_roster_ref') and
                not source.get('diagnostic_packet_selection') and
                (boundary=='system' or (source['sampling']['scope']=='node' and source['sampling']['node']=='D')),
                'invalid adoption panel capture scope')
        policy=read(policy_ref)
        if read(policy['publication_ref']).get('status')=='candidate_for_updated_parity':
            require(witness.get('purpose')=='isolated_native_boundary','candidate endpoint not isolated')
            for name, provider in providers.items():
                validate_isolated_provider(provider, witness['lanes'][name], policy)
            from bounded_tp4 import isolated_boundary_routes
            isolated_boundary_routes(read(policy['publication_ref']),
                                     source['capture']['endpoint_policy_ref'],
                                     read(source['capture']['profile_ref']))
    route_only = finite and (finite.get('admission') == 'native_route_evidence' or
                             (independent and boundary=='system'))
    if route_only:
        require(source.get('native_route_roster_ref') and source['prepare_mode'] == 'native_train_route'
                and source.get('rollout_scope') == source['sampling']['scope'] == 'system'
                and not source['native']['enabled'], 'TRAIN DAG capture requires a system evidence roster')
    elif not independent:
        require(source.get('sampled_window_ref') and source['prepare_mode'] == 'full_train_screen',
                'formal capture requires a fresh sampled window')
    require(source['policy']['current_ref'] == policy_ref, 'capture input binds a different policy')
    require(source['execution_registry'] == config['registry'], 'capture input binds a different execution registry')
    require(set(providers) <= set(witness['lanes'])
            and (assigned or route_only or independent or set(witness['lanes']) == set(providers)),
            'capture endpoint witness differs from the configured serving lanes')
    return route_only


def validate_route_publication(source, endpoint_ref):
    """Reject a stale endpoint before reserving an independent capture."""
    require(source['capture']['endpoint_policy_ref'] == endpoint_ref ==
            source['policy']['runtime_evidence_ref'],
            'capture input and registered endpoint must name the same publication')
    policy = read(source['policy']['current_ref'])
    publication = read(policy.get('admission_ref') or policy['publication_ref'])
    witness = read(endpoint_ref)
    require(witness['policy_version'] == policy['version'] and
            witness['asset_manifest_ref'] == policy['asset_manifest_ref'] and
            witness['profile_ref'] == source['capture']['profile_ref'],
            'capture endpoint, policy, or sampling profile differs')
    if 'continuous_activation_ref' in publication:
        activation = read(publication['continuous_activation_ref'])
        require(witness['lanes'] == activation['lanes'] and
                witness['profile_ref'] == activation['profile_ref'],
                'capture endpoint is outside the active policy publication; bind the new deployment first')


def capture(config, request_ref, request, root, *, prepare_only=False):
    spec, provider = settings(config)
    source = copy.deepcopy(read(request['input_ref']))
    witness = read(request['endpoint_witness_ref'])
    providers = lane_providers(config,spec,provider)
    limits = lane_limits(spec, providers)
    from capture_stage import (bounded, check_native_d_inputs, finite_admission, finite_placement,
                               prepare_bounded, producer_prompt_lengths)
    finite=spec.get('finite_capture')
    if 'finite_sources' in spec:
        finite=spec['finite_sources'][str(request['sequence'])]
    assigned = spec.get('finite_source_lanes', {}).get(str(request['sequence']))
    if assigned is not None:
        require(finite is not None and (prepare_only or config.get('_finite_lease')),
                'dedicated lanes require the finite producer owner')
        route = assigned['lane']
        require(source['sampling']['scope'] == 'node' and
                source['sampling']['node'] == assigned['node'] and route in providers,
                'scheduled node or lane differs from the prebound source')
        providers = {route: providers[route]}
        provider = providers[route]
        source['capture']['dedicated_finite_lane'] = route
    if finite is not None:
        finite_placement(finite)
        require(finite['run']==config['run_id'] and
                all(read(p['service_config'])['host_boot_id']==finite['producer_boot'] for p in providers.values()),
                'finite capture must run on the same host and boot as its serving lanes')
        source['finite_capture']=finite
    dag_evidence=validate_capture_source(config, source, request['policy_ref'], providers, witness, finite, assigned)
    boundary_scope=source['capture'].get('native_boundary_scope')
    root.mkdir(parents=True, exist_ok=True)
    cohort = root/'cohort'
    cohort.mkdir(exist_ok=True)
    fence = root/'lease'
    owner = config['run_id']+'-capture-'+str(request['sequence'])
    from session_lease import enabled,get,boundary
    session_owner=get(config) if enabled(config) else None
    finite_owner = config.get('_finite_lease')
    if finite_owner:
        remote, ready, service = (finite_owner[k] for k in ('remote','ready','service'))
    elif session_owner:
        remote,ready,service=(session_owner[k] for k in ('remote','ready','service'))
    else:remote, ready, service = lease_plan(config, provider, fence, owner, dict(request_ref=request_ref),same_host=finite is not None)
    port='remote_port' if finite is not None else 'local_port'
    urls={k:f"http://127.0.0.1:{p[port]}" for k,p in providers.items()}
    source_remote = finite_owner.get('original_remote', remote) if finite_owner else remote
    source.update(output_root=str(cohort), cohort_id='dp8-'+request_ref['sha256'][:20],
        lease_fence=dict(root=str(fence), remote=source_remote, safety_seconds=spec['safety_seconds']))
    if session_owner:source['lease_fence'].update(session_owner['source'],root=str(fence))
    if 'max_parallel_lease_probes_per_lane' in spec:
        slots=spec['max_parallel_lease_probes_per_lane']
        require(type(slots) is int and 1<=slots<=32,'invalid parallel lease probes')
        source['lease_fence']['max_parallel_probes']=slots
    source['native']['attempt_id'] = source['cohort_id']
    if 'official_index_cache_root' in spec:
        source['capture']['official_index_cache_root'] = spec['official_index_cache_root']
    for k in ('recording_macros_ref','training_input_layout','lane_storage','prepared_cache_bytes'):
        if k in spec:source['capture'][k]=spec[k]
    if 'static_supply_ref' in spec:
        source['capture']['static_supply_ref']=spec['static_supply_ref']
    if 'prompt_length_index_ref' in spec:
        source['capture']['prompt_length_index_ref'] = spec['prompt_length_index_ref']
    if spec.get('continuous_training'):
        project_screen_parser(source,spec)
    if 'dispatch_unit' in spec:source['capture']['dispatch_unit']=spec['dispatch_unit']
    if 'native_route_evidence' in spec:
        value=spec['native_route_evidence']
        require(type(value) is bool and (not value or source['sampling']['scope']=='system'),
                'native_route_evidence requires a system capture window')
        source['capture']['native_route_evidence']=value
        if dag_evidence:
            require(value and spec.get('native_workflow_ref') and
                    source.get('rollout_scope') == 'system' and not source['native']['enabled'],
                    'independent TRAIN route evidence requires the configured workflow')
            source['capture']['native_workflow_ref'] = spec['native_workflow_ref']
            if 'first_error' in spec:
                source['capture']['first_error']=spec['first_error']
            if 'train_demand' in spec:
                source['capture']['train_demand'] = spec['train_demand']
    if boundary_scope=='system':
        require(dag_evidence and source['capture'].get('native_workflow_ref')
                and source['capture'].get('dispatch_unit')=='workflow_batch',
                'system boundary must use the configured openJiuwen workflow')
    overlap=spec.get('overlap_fresh_preparation',False)
    require(type(overlap) is bool and (not overlap or
            (finite is not None and source['capture'].get('dispatch_unit')=='training_batch')),
            'overlapped preparation requires finite training_batch dispatch')
    source['capture'].update(lanes=list(providers),episode_concurrency={k:limits[k] for k in providers},
        endpoint_policy_ref=request['endpoint_witness_ref'],lane_transports={k:dict(
            local_endpoint=urls[k]+'/v1/chat/completions',remote_endpoint=read(p['service_ready'])['endpoint'])
            for k,p in providers.items()})
    if boundary_scope=='D':
        source['capture'].update(dispatch_unit='recording',episode_concurrency=dict.fromkeys(providers,1))
    source['policy']['runtime_evidence_ref'] = request['endpoint_witness_ref']
    source['authorization'] = capture_authority(config, request)
    bind_rollout_output(source, spec, providers)
    source['budget'] = capture_budget(config, request, source)
    root = preparation_root(root, source, session_owner, request_ref, request, config)
    cohort = root/'cohort'
    cohort.mkdir(parents=True, exist_ok=True)
    fence = root/'lease'
    source['output_root'] = str(cohort)
    source['lease_fence']['root'] = str(fence)
    if 'native_d_output_contract' in spec:
        require(dag_evidence or boundary_scope=='D',
                'D contract override requires a native TRAIN DAG or frozen D boundary')
        profile = native_route_output_profile(source, spec['native_d_output_contract'])
        source['capture']['native_d_profile_ref'] = write(root/'NATIVE-D-PROFILE.json', profile)
    source_ref = write(root/'CAPTURE.json', source)
    from iteration import original_controller
    from provider_policy import observe_resident
    terminal = root/'DRAINED.json'
    if not terminal.exists():
        prepared=root/'PREPARED.json'
        if finite is not None:
            if dag_evidence or boundary_scope=='D':
                check_native_d_inputs(source, cohort)
            prepared_ref=prepare_bounded(source_ref,cohort)
            producer_prompt_lengths(cohort)
            if prepare_only:
                if boundary_scope and source['capture'].get('native_boundary_roster_ref'):
                    finite_admission(finite,cohort)
                return prepared_ref
            if finite.get('admission','training') == 'training':
                registration=Path(finite['registration_root'])/'REGISTERED.json'
                until=min(config['deadline_epoch']-time.time(),finite['wait_seconds'])+time.monotonic()
                while not registration.is_file():
                    if session_owner:session_owner['local'].check_local()
                    remaining=until-time.monotonic()
                    require(remaining>0,'finite registration not ready; retain original prepared window')
                    time.sleep(min(remaining,finite['poll_seconds']))
            finite_admission(finite,cohort)
        elif not prepared.exists() and not (cohort/'RUN-BOOT.json').exists():
            result=bounded(source_ref, cohort, 'prepare')
            require(result['can_dispatch'] is True,'capture preparation incomplete')
            write(prepared,dict(source=source_ref,input=pin(cohort/'INPUT.json'),
                                selected=pin(cohort/'SELECTED.json'),
                                **{k:result[k] for k in ('annotation_batch_ref',) if k in result}))
        active_fence = None
        if finite_owner and 'recovery_ref' in finite_owner:
            # Keep the prepared wire/Clock and the old fence receipts immutable.
            fence = fence/'recovery'/Path(finite_owner['root']).name
            active_fence = dict(source['lease_fence'], root=str(fence), remote=remote)
        if finite_owner:
            require(not (Path(finite_owner['root'])/'DRAIN').exists(),'finite producer drained')
            write(fence/'REMOTE-LEASE.json',read(Path(finite_owner['root'])/'REMOTE-LEASE.json'))
        elif session_owner:
            write(fence/'REMOTE-LEASE.json',read(session_owner['root']/'REMOTE-LEASE.json'))
            session_owner['local'].check_local()
        else:acquire(fence, remote, provider, ready, service)
        with ExitStack() as stack:
            sessions=[]
            for lane,p in providers.items():
                directory=fence/lane
                write(directory/'REMOTE-LEASE.json',read(fence/'REMOTE-LEASE.json'))
                session_ref=write(directory/'SESSION.json',dict(resident_provider=p,devices=p['devices'],
                    kind='candidate',policy_ref=request['policy_ref'],endpoint_witness_ref=request['endpoint_witness_ref'],
                    adapter_digest=read(read(witness['lanes'][lane])['activation_ref'])['weights_ref']['sha256']))
                call=dict(provider=p,policy_session_ref=session_ref)
                session=read(session_ref)
                with provider_modules() as (_, data_provider, _, _):
                    active=(dict(lane=lane,activation_ref=read(witness['lanes'][lane])['activation_ref']) if session_owner or finite_owner else observe_resident(call,directory,session,'open'))
                    write(directory/'PROVIDER-ACTIVE.json',active)
                    if finite is None:
                        tunnel=data_provider.tunnel(dict(provider=p,remote_provider_guard=remote),directory)
                        stack.callback(close_tunnel,tunnel)
                sessions.append((call,directory,session))
            if (fence/'DRAIN').exists() or (fence/'LEASE-LOST.json').exists():
                require(not finite_owner,'dedicated capture needs original request reconciliation')
                for url in urls.values():idle(url,spec['drain_timeout_seconds'])
                rearm_unissued_capture(config, request_ref, request, cohort, fence, list(providers))
            # Every physical contact first creates its episode directory and
            # reserves against the original ledger. On restart retain the
            # complete reconciliation sweep, even when only one lane ran.
            prepare_ahead=(overlap and not (cohort/'groups').exists()
                           and (finite_owner or original_controller().usage(config)['unknown']==0))
            if len(providers)==1:
                bounded(source_ref,cohort,'lane',lane=next(iter(providers)),prepare_ahead=prepare_ahead,
                        active_fence=active_fence)
            else:
                collect_lanes(source_ref,cohort,list(providers),fence,prepare_ahead=prepare_ahead,
                              active_fence=active_fence)
            result=bounded(source_ref,cohort,'close')
            write(root/'GENERATION-RESULT.json',result)
            for url in urls.values():idle(url,spec['drain_timeout_seconds'])
            usage=original_controller().usage(config)
            if finite_owner:
                check_window_accounting(cohort, config['registry']['path'],
                                        system=source['sampling']['scope']=='system')
            else:
                require(usage['unknown']==0,'formal capture has unresolved request outcomes')
            with provider_modules():
                for call,directory,session in sessions:
                    local_close=dict(terminal_verified=True,unknown_requests=0,session_ref=call['policy_session_ref'])
                    if finite_owner:
                        closed=dict(local_close,lease_ref=pin(Path(finite_owner['root'])/'REMOTE-LEASE.json'))
                    elif session_owner:
                        closed=boundary(config,local_close)
                    else:
                        closed=observe_resident(call,directory,session,'close')
                    write(directory/'PROVIDER-CLOSED.json',closed)
            write(terminal,dict(terminal_verified=True,unknown_requests=0,usage=usage,
                  request_ref=request_ref,generation_closed_ref=result['generation_closed_ref'],
                  closed_lanes={c['provider']['lane']:pin(d/'PROVIDER-CLOSED.json') for c,d,_ in sessions}))
    evidence = read(terminal)
    require(not prepare_only,'cannot prepare a terminal capture')
    result = read(root/'GENERATION-RESULT.json')
    require(evidence['request_ref'] == request_ref and
            evidence['generation_closed_ref'] == result['generation_closed_ref'],
            'terminal capture evidence differs')
    if boundary_scope:
        result = dict(result, boundary_outcome_ref=write(root/'BOUNDARY-OUTCOME.json', dict(
            prepared_ref=pin(root/'PREPARED.json'),endpoint_ref=request['endpoint_witness_ref'],
            closure_ref=pin(terminal),generation_inventory_ref=result['generation_inventory_ref'])))
    if session_owner:
        closure=write(root/'SESSION-BOUNDARY.json',boundary(config,evidence))
        return dict(result,resident_boundary_ref=closure,charged_tokens_upper=evidence['usage']['cost_units'])
    if finite_owner:
        closure=write(root/'FINITE-LANE-BOUNDARY.json',dict(status='session_held',terminal=evidence,
                      lease_ref=pin(Path(finite_owner['root'])/'REMOTE-LEASE.json')))
        return dict(result,resident_boundary_ref=closure,charged_tokens_upper=evidence['usage']['cost_units'])
    released = write(root/'RELEASED.json', release(fence, remote, service, evidence,
                                                    spec['drain_timeout_seconds']))
    if 'timeshared_lanes' in spec:
        from timeshared_rollout import stop_after_capture
        stop_after_capture(provider,service,ready,evidence,released,root)
    return dict(result, resident_release_ref=released, charged_tokens_upper=evidence['usage']['cost_units'])


def run(config, request_ref, directory):
    request = read(request_ref)
    root = Path(request['output_root'])
    root.mkdir(parents=True, exist_ok=True)
    if request['stage'] == 'endpoint':
        payload = endpoint(config, request, root)
    else:
        require(request['stage'] == 'capture' and not request['extra'].get('purpose'),
                'formal rollout stage does not consume diagnostic requests')
        payload = capture(config, request_ref, request, root)
    write(Path(directory)/'RESPONSE.json', dict(status='complete', fixture=False,
          request_ref=request_ref, **payload))


def check_window_accounting(cohort, registry, *, system=False):
    """Check exactly the calls in the closed window, even if another lane is in flight."""
    import sqlite3
    plan = read(cohort/'SELECTED.json')
    source = read(cohort/'INPUT.json')
    size = (1 if source['capture'].get('native_boundary_scope') or source['capture'].get('first_error')
            else read(source['learning_config_ref'])['kernel']['G'])
    with sqlite3.connect(Path(registry).as_uri()+'?mode=ro', uri=True) as db:
        for draw in plan['draws']:
            directory = cohort/'groups'/str(draw['draw_index'])
            episodes = list(directory.glob('episode-*/GENERATED.json'))
            require(len(episodes)==size, 'dedicated window did not close all candidates')
            for episode in episodes:
                calls = read(episode)['calls']
                require(bool(calls) if system else len(calls)==1,
                        'dedicated window has incomplete node calls')
                request_ids = [call['packet']['request_id'] for call in calls]
                require(len(request_ids) == len(set(request_ids)), 'duplicate request in closed episode')
                for request_id in request_ids:
                    status = db.execute('SELECT status FROM spend WHERE id=?', (request_id,)).fetchone()
                    require(status == ('known',), 'dedicated lane has a nonterminal ledger entry')


def dedicated_lanes(experiment, config, rows):
    routing = experiment.get('producer_lane_by_node')
    if routing is None:
        return {}
    spec, primary = settings(config)
    providers = lane_providers(config, spec, primary)
    require(isinstance(routing, dict) and len(routing) == len(providers)
            and set(routing.values()) == set(providers), 'one distinct producer lane per node is required')
    found = {}
    for name, row in rows.items():
        sampling = read(row['input_ref'])['sampling']
        node = sampling.get('node')
        require(sampling['scope'] == 'node' and node in routing and
                experiment['producer_plan']['capture_sessions'][name]['lanes'] == [routing[node]],
                'dedicated producer route differs from the reserved source')
        found[str(row['sequence'])] = dict(node=node, lane=routing[node])
    require({item['node'] for item in found.values()} == set(routing), 'dedicated lane lacks a source')
    return found


def produce_lane(config, rows):
    for _, _, marker, _ in rows:
        require(not (Path(config['_finite_lease']['root'])/'DRAIN').exists(), 'dedicated producer drained')
        ref = pin(marker)
        response=marker.parent/'RESPONSE.json'
        if not response.is_file():
            run(config, ref, marker.parent)
        proof=read(response)
        boundary=read(proof['resident_boundary_ref'])
        owner_root=Path(config['_finite_lease']['root'])
        owner = config['_finite_lease']
        retired = owner_root.parent/'FINITE-PRODUCER-RECONCILED.json'
        previous = (read(owner['recovery_ref'])['closed_responses'] if 'recovery_ref' in owner
                    else read(retired)['closed_responses'] if retired.is_file() else {})
        correct_owner=(boundary['lease_ref']==pin(owner_root/'REMOTE-LEASE.json')
                       or previous.get(ref['sha256'])==pin(response))
        require(proof['status']=='complete' and proof['fixture'] is False
                and proof['request_ref']==ref and boundary['status']=='session_held'
                and correct_owner
                and boundary['terminal']['request_ref']==ref
                and boundary['terminal']['unknown_requests']==0
                and boundary['terminal']['generation_closed_ref']==proof['generation_closed_ref'],
                'invalid dedicated lane response')
    return {name:pin(marker.parent/'RESPONSE.json') for name,_,marker,_ in rows}


def finite_lease_plan(config, root):
    _, primary = settings(config)
    fence = root/'finite-producer-lease'
    remote, ready, service = lease_plan(config, primary, fence, config['run_id']+'-producer',
                                      dict(iteration_ref=pin(config['_path'])), same_host=True)
    return dict(root=str(fence),remote=remote,ready=ready,service=service)


def check_sampling_protocol(providers, requests, timeout):
    """Check the actual serving path without reserving or generating a completion."""
    from urllib.error import URLError
    from urllib.request import HTTPRedirectHandler, ProxyHandler, build_opener

    class NoRedirect(HTTPRedirectHandler):
        def redirect_request(self, *args, **kwargs):
            return None

    opener = build_opener(ProxyHandler({}), NoRedirect())
    for lane, provider in providers.items():
        expected = []
        for _, _, _, request in requests:
            witness = read(request['endpoint_witness_ref'])
            ref = read(witness['lanes'][lane])['activation_ref']
            active = read(ref)
            expected.append(dict(activation_sha256=ref['sha256'], adapter_id=active['adapter_id'],
                                 policy_version=active['policy_version'],
                                 adapter_sha256=active['weights_ref']['sha256']))
        require(expected and all(row == expected[0] for row in expected),
                'TRAIN DAG windows selected different serving activations')
        url = f"http://127.0.0.1:{provider['remote_port']}/_omni/sampling-activation"
        try:
            with opener.open(url, timeout=timeout) as response:
                require(response.status == 200, 'sampling activation endpoint rejected the check')
                actual = json.loads(response.read(4096))
        except (OSError, URLError, ValueError) as exc:
            raise ValueError(f'TRAIN DAG lane {lane} lacks the sampled activation protocol') from exc
        require(actual == expected[0], f'TRAIN DAG lane {lane} has a different live sampling activation')


def reconcile_dag_journals(requests, registry, usage):
    """Only accept native contacts with both a durable response and known spend."""
    import hashlib
    import sqlite3
    from capture_stage import replay_journal_reader

    baseline = requests[0][3]['usage_before']
    require(usage['unknown'] == 0 and all(row[3]['usage_before'] == baseline for row in requests),
            'dedicated capture requires original request reconciliation')
    seen = set()
    with sqlite3.connect(Path(registry).as_uri()+'?mode=ro', uri=True) as db:
        for _, _, marker, request in requests:
            cohort = Path(request['output_root'])/'cohort'
            require(read(marker) == request, 'original request changed before recovery')
            with replay_journal_reader(cohort) as journal:
                for episode in cohort.glob('groups/*/episode-*'):
                    directory = episode/'native-journal'
                    members = {}
                    for path in directory.glob('*.json'):
                        key, kind, _ = path.name.split('.')
                        members.setdefault(key, set()).add(kind)
                    for key, kinds in members.items():
                        require(kinds == {'intent', 'dispatch', 'response'},
                                'unfinished native contact requires original reconciliation')
                        intent = read(directory/(key+'.intent.json'))
                        rid = intent['request_id']
                        require(hashlib.sha256(rid.encode()).hexdigest() == key and rid not in seen
                                and db.execute('SELECT status FROM spend WHERE id=?', (rid,)).fetchone() == ('known',),
                                'native contact differs from the original spend ledger')
                        require(journal(episode, intent['identity']).inspect(rid)['state'] == 'observed',
                                'native response is not recoverable')
                        seen.add(rid)
    require(usage['requests'] - baseline['requests'] == len(seen),
            'original spend watermark differs from recovered native journals')
    return len(seen)


def reconcile_dedicated_dag(config, owner, primary, providers, requests, timeout):
    fence = Path(owner['root'])
    original = owner['remote']
    closed = {}
    while (fence/'DRAIN').exists():
        drain = read(fence/'DRAIN')
        prior_ref = pin(fence/'REMOTE-LEASE.json')
        prior = read(prior_ref)
        require(drain['reason'] == 'dedicated lane failed; reconcile original requests'
                and prior['remote'] == owner['remote'] and owner['remote'].get('transport') == 'local_cpu_control',
                'unsupported dedicated producer recovery')
        state = prior['state']
        boot = Path('/proc/sys/kernel/random/boot_id').read_text().strip()
        require(boot == state['boot'] == owner['service']['host_boot_id'], 'original producer boot changed')
        epoch = fence/'recovery'
        marker = epoch/'RECONCILED.json'
        if marker.is_file():
            recovery = pin(marker)
            verified = read(recovery)
            require(verified['prior'] == prior_ref and verified['drain'] == pin(fence/'DRAIN')
                    and verified['run'] == config['run_id'] and verified['boot'] == boot,
                    'existing dedicated producer reconciliation changed')
            closed = dict(verified['closed_responses'])
        else:
            recovery = None
        if recovery is None:
            recovery = finalize_dedicated_drain(config, primary, providers, requests, timeout, prior_ref,
                                                state, fence, marker, closed, boot)
        owner_id = config['run_id']+'-producer-recovery-'+recovery['sha256'][:16]
        fence = epoch/owner_id
        remote, ready, service = lease_plan(config, primary, fence, owner_id,
             dict(iteration_ref=pin(config['_path']), recovery_ref=recovery), same_host=True)
        owner = dict(root=str(fence), remote=remote, ready=ready, service=service,
                     original_remote=original, recovery_ref=recovery)
    return owner


def finalize_dedicated_drain(config, primary, providers, requests, timeout, prior_ref,
                             state, fence, reconciliation_path, closed, boot):
    import fcntl
    from iteration import original_controller

    with ExitStack() as locks:
        for _, _, _, request in requests:
            cohort = Path(request['output_root'])/'cohort'
            guard = locks.enter_context((cohort/'COHORT.guard').open('ab'))
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            proc_stat = (Path('/proc')/str(state['pid'])/'stat').read_text().rsplit(')', 1)[1].split()
        except FileNotFoundError:
            pass
        else:
            require(proc_stat[0] in ('Z', 'X') or int(proc_stat[19]) != state['start_ticks'],
                    'original lease owner is still live')
        usage = original_controller().usage(config)
        count = reconcile_dag_journals(requests, config['registry']['path'], usage)
        with Path(primary['guard_path']).open('rb') as guard:
            stat = os.fstat(guard.fileno())
            require((stat.st_dev, stat.st_ino) == (state['guard_device'], state['guard_inode']),
                    'original resource guard changed')
            fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for provider in providers.values():
                idle(f"http://127.0.0.1:{provider['remote_port']}", timeout)
            for _, _, marker, _ in requests:
                response = marker.parent/'RESPONSE.json'
                if not response.is_file():
                    continue
                ref = pin(response)
                request_ref = pin(marker)
                if closed.get(request_ref['sha256']) == ref:
                    continue
                boundary = read(read(ref)['resident_boundary_ref'])
                require(boundary['lease_ref'] == prior_ref, 'closed response has different lease custody')
                closed[request_ref['sha256']] = ref
            return write(reconciliation_path, dict(prior=prior_ref, drain=pin(fence/'DRAIN'),
                             run=config['run_id'], boot=boot, known=count, usage=usage, closed_responses=closed))


def produce_dedicated(config, root, requests, *, route_only=False):
    """One physical lease; each lane consumes its own ordered sources."""
    from concurrent.futures import ProcessPoolExecutor, as_completed
    from multiprocessing import get_context
    from iteration import original_controller
    spec, primary = settings(config)
    providers = lane_providers(config,spec,primary)
    owner=config['_finite_lease']
    if route_only:
        owner = reconcile_dedicated_dag(config, owner, primary, providers, requests, spec['drain_timeout_seconds'])
        config = dict(config, _finite_lease=owner)
    fence=Path(owner['root'])
    remote, ready, service=(owner[k] for k in ('remote','ready','service'))
    terminal_path=fence/'TERMINAL.json'
    if not terminal_path.exists():
        require(not (fence/'DRAIN').exists(), 'reconcile the failed dedicated producer before continuing')
        preflight=fence/'PROVIDERS-CHECKED.json'
        if not preflight.exists():
            observed={}
            with provider_modules() as (_, data_provider, _, _):
                for lane, provider in providers.items():
                    actual=data_provider.preflight(dict(provider=provider,remote_provider_guard=remote))
                    expected=read(provider['service_ready'])
                    require(actual['container']==expected['container_id'] and
                            actual['boot']==service['host_boot_id'], 'dedicated provider preflight drift')
                    observed[lane]=actual
            write(preflight,observed)
        acquire(fence,remote,primary,ready,service)
        held=read(fence/'REMOTE-LEASE.json')['state']
        require(all((row['guard_inode'],row['guard_device'])==(held['guard_inode'],held['guard_device'])
                    for row in read(preflight).values()), 'dedicated provider guard changed before acquisition')
        try:
            if route_only:
                check_sampling_protocol(providers, requests, spec['drain_timeout_seconds'])
                # A DAG window already fans out over its configured lanes inside capture().
                done = produce_lane(config, requests)
            else:
                queues = {lane:[] for lane in providers}
                for row in requests:
                    queues[spec['finite_source_lanes'][str(row[1]['sequence'])]['lane']].append(row)
                done={}
                with ProcessPoolExecutor(len(queues),mp_context=get_context('fork')) as workers:
                    futures = [workers.submit(produce_lane,config,rows) for rows in queues.values()]
                    for future in as_completed(futures):
                        done.update(future.result())
        except BaseException:
            write(fence/'DRAIN',dict(reason='dedicated lane failed; reconcile original requests'))
            if route_only:
                # Failed CPU preparation can leave a held guard even if the
                # provider never received a request. Close it while the owner
                # is still alive, using the same ledger and queue as dispatch.
                usage = original_controller().usage(config)
                if usage['unknown'] == 0 and all(usage == value['usage_before'] for _,_,_,value in requests):
                    for provider in providers.values():
                        idle(f"http://127.0.0.1:{provider['remote_port']}", spec['drain_timeout_seconds'])
                    evidence = dict(terminal_verified=True, unknown_requests=0, responses={},
                                    usage=usage, dispatch_started=False,
                                    requests=[pin(marker) for _,_,marker,_ in requests])
                    write(fence/'FAILED-UNISSUED.json', evidence)
                    write(fence/'FAILED-UNISSUED-RELEASED.json',
                          release(fence, remote, service, evidence, spec['drain_timeout_seconds']))
            raise
        for provider in providers.values():
            idle(f"http://127.0.0.1:{provider['remote_port']}",spec['drain_timeout_seconds'])
        usage = original_controller().usage(config)
        require(usage['unknown']==0,'dedicated producer has unresolved request outcomes')
        write(terminal_path,dict(terminal_verified=True,unknown_requests=0,responses=done,usage=usage))
    terminal=read(terminal_path)
    release_ref=write(fence/'RELEASED.json',release(fence,remote,service,terminal,spec['drain_timeout_seconds']))
    return dict(responses=terminal['responses'],unknown_requests=0,release_ref=release_ref)


def reconcile_failed_run(root):
    """Account for the original failed DAG window without dispatching more requests."""
    import fcntl
    from storage import configure_scope, environment

    require(root.is_absolute() and root == root.resolve() and (root/'iteration.guard').is_file(),
            'expected the original local run directory')
    intent = read(pin(root/'FINITE-PRODUCER.json'))
    config = read(intent['iteration'])
    require(Path(config['output_root']) == root, 'original producer run directory changed')
    fence = root/'finite-producer-lease'
    held = read(pin(fence/'REMOTE-LEASE.json'))
    configure_scope(root, config['client_storage_bytes'], config['run_id']+':client', held['state']['boot'],
                    noncheckpoint_limit_bytes=config.get('client_noncheckpoint_limit_bytes'))
    environment(root, config['client_storage_bytes'])
    with (root/'iteration.guard').open('rb') as guard:
        fcntl.flock(guard, fcntl.LOCK_EX | fcntl.LOCK_NB)
        config['_path'] = intent['iteration']['path']
        requests = []
        for name, row in sorted(intent['requests'].items(), key=lambda item: item[1]['sequence']):
            marker = root/'mailbox'/f"{row['sequence']:04d}-capture"/'REQUEST.json'
            request = read(pin(marker))
            require(request['config_ref'] == intent['iteration'] and request['input_ref'] == row['input_ref']
                    and request['endpoint_witness_ref'] == row['endpoint_ref'],
                    'original request differs from the producer intent')
            requests.append((name, row, marker, request))
        require(requests and (fence/'DRAIN').is_file(), 'no failed dedicated capture to reconcile')
        spec, primary = settings(config)
        providers = lane_providers(config, spec, primary)
        owner = reconcile_dedicated_dag(config, finite_lease_plan(config, root), primary, providers,
                                        requests, spec['drain_timeout_seconds'])
        return dict(reconciliation_ref=owner['recovery_ref'], dispatch=False)


def check_experiment_runtime_image(experiment):
    """Bind independently attested serving lanes to the configured FSDP image."""
    expected = experiment.get('runtime_image')
    if expected is None:
        # Historical configurations stay readable with their original image bindings.
        return
    import re
    require(isinstance(expected, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', expected)
            and experiment.get('training_image', expected) == expected,
            'experiment roles require the same immutable runtime image')
    verified = set()
    for src in experiment['capture_requests'].values():
        witness_ref = src['endpoint_ref']
        witness_key = (witness_ref['path'], witness_ref['sha256'], witness_ref.get('bytes'))
        if witness_key in verified:
            continue
        witness = read(witness_ref)
        require(witness['lanes'], 'runtime image binding requires attested serving lanes')
        for lane_name, lane_ref in witness['lanes'].items():
            activation = read(read(lane_ref)['activation_ref'])
            require(activation['service_identity']['image'] == expected,
                    'serving lane image differs from experiment runtime: ' + lane_name)
        verified.add(witness_key)


def produce(iteration_path, experiment_path, site, *, prepare_only=False):
    """Use the original mailbox for rollout only; the resident actor owns updates."""
    import fcntl
    from multimodal_jev.local_config import load_config
    from capture_stage import finite_placement
    from iteration import stage_request,request
    from storage import configure_scope,environment
    experiment,provenance=load_config(experiment_path,site)
    require(experiment['schema']=='finite-experiment-v1','expected the unified finite experiment')
    check_experiment_runtime_image(experiment)
    output_macros={'ROLLOUT_COMPLETION_TOKENS_BY_NODE','ROLLOUT_CONTEXT_LIMIT'}
    requested_macros=output_macros.intersection(read(site)['macros'])
    if experiment.get('producer_plan',{}).get('supply')=='teacher_forced':
        require(experiment['rollout_output']['completion_tokens_by_node']==
                experiment['producer_plan']['completion_tokens_by_node'],
                'serving and direct PG completion horizons differ')
    require(requested_macros.issubset(provenance['macros_used']),
            'the experiment template did not consume the site output configuration')
    plan=experiment['producer_plan'];placement=experiment['capture_placement']
    finite_placement(placement)
    route_only = placement.get('admission') == 'native_route_evidence'
    boundary_only = placement.get('admission') == 'native_boundary'
    if plan.get('supply')=='teacher_forced':
        require(route_only or boundary_only, 'direct PG rollout must publish independent native evidence')
    source_rows=experiment['capture_requests'];sessions=plan['capture_sessions']
    require(set(source_rows)==set(sessions) and placement['source'] in source_rows and
            all(type(r['sequence']) is int and r['sequence']>0 for r in source_rows.values()) and
            len({r['sequence'] for r in source_rows.values()})==len(source_rows),
            'one original capture request is required per configured source')
    config=read(pin(iteration_path));root=Path(config['output_root'])
    require(root.is_absolute() and root==root.resolve() and config['run_id']==plan['run']==placement['run']
            and plan['stream']==placement['stream'] and plan['output_root']==placement['registration_root']
            and config['formal_rollout'].get('continuous_training')
            and not config['formal_rollout'].get('resource_session') and
            'timeshared_lanes' not in config['formal_rollout'],
            'finite producer requires a dedicated original rollout configuration')
    configure_scope(root,config['client_storage_bytes'],config['run_id']+':client',placement['producer_boot'],
                    noncheckpoint_limit_bytes=config.get('client_noncheckpoint_limit_bytes'))
    environment(root,config['client_storage_bytes'])
    with (root/'iteration.guard').open('ab') as guard:
        fcntl.flock(guard,fcntl.LOCK_EX|fcntl.LOCK_NB)
        require(not (root/'CURSOR.json').exists(),'original training iteration already owns this namespace')
        spec=dict(config['formal_rollout'],finite_sources={
            str(row['sequence']):dict(placement,source=name) for name,row in source_rows.items()})
        routes=dedicated_lanes(experiment,config,source_rows)
        if route_only or boundary_only:
            sources = [read(row['input_ref']) for row in source_rows.values()]
            requires_dag = route_only or any(s['capture'].get('native_boundary_scope')=='system' for s in sources)
            require(not routes and (not requires_dag or experiment.get('native_workflow_ref')),
                    'independent TRAIN route evidence requires a workflow profile')
            d_contract = experiment.get('native_d_output_contract')
            require(not requires_dag or d_contract is not None or (root/'FINITE-PRODUCER-CONFIG.json').is_file(),
                    'new TRAIN DAG windows require a configured D JSON prompt contract')
            # Each independent boundary invocation is one arm and one scope.
            if boundary_only:
                require(len(sources)==1,'use one immutable window per terminal arm and scope')
            if requires_dag:
                spec.update(native_route_evidence=True, dispatch_unit='workflow_batch',
                            native_workflow_ref=experiment['native_workflow_ref'])
            if route_only and plan.get('supply')=='teacher_forced':
                from recording_dispatch import dispatch_settings, feedback_path
                from curriculum import sampling_phase
                from stream_cursor import package_schedule
                queue_settings=read(plan['settings_ref'])
                packaging=queue_settings['packaging']
                dispatch=dispatch_settings(packaging)
                if 'first_error' in packaging:
                    from train_first_error import validate
                    spec['first_error']=validate(packaging['first_error'])
                elif dispatch:
                    _,_,_,width=package_schedule(queue_settings,plan['actor_geometry']['world'],direct_pg=True)
                    targets=packaging.get('recordings_per_node_per_package')
                    if targets is None:
                        step=(read(plan['boundary_checkpoint_ref'])['clock']['successful_optimizer_steps']
                              if 'previous_generation_ref' in plan else 0)
                        _,targets=sampling_phase(packaging['sampling_curriculum'],step,width)
                    spec['train_demand']=dict(path=str(feedback_path(plan)),anchor=plan['policy_ref']['sha256'],
                        targets=targets,**dispatch)
            spec['overlap_fresh_preparation']=False
            if d_contract is not None:
                spec['native_d_output_contract'] = d_contract
            from capture_stage import check_native_route_inputs
            sizing = dict(config, formal_rollout=spec)
            _, primary = settings(sizing)
            providers = lane_providers(sizing, spec, primary)
            for row in source_rows.values():
                source = read(row['input_ref'])
                if boundary_only:
                    require(source['capture']['endpoint_policy_ref']==row['endpoint_ref']
                            and (prepare_only or source['capture'].get('native_boundary_roster_ref')),
                            'boundary requires the registered endpoint and locked roster before dispatch')
                needs_dag=validate_capture_source(config, source, plan['policy_ref'], providers,
                                                 read(row['endpoint_ref']), placement, None)
                validate_route_publication(source, row['endpoint_ref'])
                if d_contract is not None and (needs_dag or source['capture'].get('native_boundary_scope')=='D'):
                    native_route_output_profile(source, d_contract)
                if needs_dag:
                    check_native_route_inputs(source)
        if routes:
            spec['finite_source_lanes']=routes
            if any(route['node']=='S1' for route in routes.values()):
                from s1_reply_parser import make_parser
                require(spec.get('screened_s1_parser_refs'),'missing configured parser for S1')
                make_parser(spec['screened_s1_parser_refs'])
        if 'rollout_output' in experiment:
            require('rollout_output' not in spec or spec['rollout_output'] == experiment['rollout_output'],
                    'iteration and experiment output limits differ')
            spec['rollout_output'] = experiment['rollout_output']
        if spec.get('rollout_output') is not None:
            sizing = dict(config, formal_rollout=spec)
            _, primary = settings(sizing)
            providers = lane_providers(sizing, spec, primary)
            reservations = []
            for row in source_rows.values():
                source = read(row['input_ref'])
                bind_rollout_output(source, spec, providers)
                reservations.append(source['budget'])
            stage = dict(config['stage_budgets']['capture'])
            stage.update(tokens_upper=max(stage['tokens_upper'],
                                           3 * max(row['capture_logical_tokens_upper'] for row in reservations)),
                         requests_upper=max(stage['requests_upper'], max(row['max_requests'] for row in reservations)))
            config = dict(config, stage_budgets=dict(config['stage_budgets'], capture=stage))
        config=dict(config,formal_rollout=spec)
        # Preserve original stage_request's configuration hash across restarts.
        intent=write(root/'FINITE-PRODUCER-CONFIG.json',config)
        write(root/'FINITE-PRODUCER.json',dict(original=pin(iteration_path),iteration=intent,
              provenance=provenance,requests=source_rows))
        config['_path']=intent['path']
        requests=[]
        before=None
        for name,row in sorted(source_rows.items(),key=lambda item:item[1]['sequence']):
            sequence=row['sequence'];input_ref=row['input_ref'];witness=row['endpoint_ref']
            mailbox=root/'mailbox'/f'{sequence:04d}-capture'
            marker=mailbox/'REQUEST.json'
            if marker.exists():
                value=read(marker)
            else:
                value=stage_request(config,sequence,'capture',input_ref,plan['policy_ref'],witness)
                before=value['usage_before'] if before is None else before
                require(value['usage_before']==before,'request usage changed during registration')
            cohort=Path(value['output_root'])/'cohort'
            require(value['config_ref']==intent and value['input_ref']==input_ref
                    and value['policy_ref']==plan['policy_ref'] and value['endpoint_witness_ref']==witness
                    and str(cohort)==sessions[name]['capture_root'],'finite original request differs')
            requests.append((name,row,marker,value))
        if before is not None:
            require(not any((m.parent/'RESPONSE.json').exists() for _,_,m,_ in requests) and
                    before['cost_units']+sum(v['budget']['tokens_upper'] for _,_,_,v in requests)
                    <=config['budget']['total_tokens'],'combined rollout reservation exceeds the original budget')
        for _,_,marker,value in requests:
            write(marker,value)
        if routes or route_only or boundary_only:
            config['_finite_lease']=finite_lease_plan(config,root)
        for _,_,marker,value in requests:
            ref=pin(marker)
            output=Path(value['output_root'])
            if not (output/'DRAINED.json').exists():
                capture(config,ref,value,output,prepare_only=True)
        if prepare_only:
            return dict(prepared=len(requests),dispatch=False)
        if route_only or boundary_only:
            result=produce_dedicated(config,root,requests,route_only=True)
            closed_ref = write(root/'FINITE-PRODUCER-CLOSED.json',result)
            if boundary_only:
                from pg_boundary_native import terminal_projection

                response, = result['responses'].values()
                outcome = read(response)['boundary_outcome_ref']
                projection = root/'BOUNDARY-PROJECTION.json'
                if projection.is_file():
                    ref = pin(projection)
                    prior = read(ref)
                    require(prior['schema']=='omni-native-boundary-projection-v1'
                            and prior['outcome_ref']==outcome, 'closed boundary projection differs')
                else:
                    write(projection, dict(schema='omni-native-boundary-projection-v1',
                        outcome_ref=outcome, members=terminal_projection(outcome, read=read)))
            return closed_ref
        archive=Path(experiment['consumer']['archive_root'])
        require(str(archive)==experiment['roles']['archive']['archive_root'] and archive.is_absolute()
                and archive==archive.resolve(),'inconsistent archive binding')
        from package_flow import archive_headroom
        roles=experiment['roles']
        archive_headroom(archive if archive.is_dir() else archive.parent,roles['archive']['archive_workload_bytes'],
                         min_free_bytes=roles.get('archive_min_free_bytes'))
        if routes:
            result=produce_dedicated(config,root,requests)
            return write(root/'FINITE-PRODUCER-CLOSED.json',result)
        done={}
        for name,row,marker,value in requests:
            request(config,root,row['sequence'],'capture',row['input_ref'],plan['policy_ref'],row['endpoint_ref'])
            done[name]=pin(marker.parent/'RESPONSE.json')
        return write(root/'FINITE-PRODUCER-CLOSED.json',dict(responses=done,unknown_requests=0))


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--iteration',type=Path)
    p.add_argument('--experiment',type=Path)
    p.add_argument('--site',type=Path)
    p.add_argument('--prepare-only',action='store_true')
    p.add_argument('--reconcile-run',type=Path)
    a=p.parse_args()
    if a.reconcile_run:
        if a.iteration or a.experiment or a.site or a.prepare_only:
            p.error('--reconcile-run is a standalone operation')
        result = reconcile_failed_run(a.reconcile_run)
    else:
        if not all((a.iteration,a.experiment,a.site)):
            p.error('set --iteration, --experiment and --site')
        result = produce(a.iteration,a.experiment,a.site,prepare_only=a.prepare_only)
    print(json.dumps(result))
