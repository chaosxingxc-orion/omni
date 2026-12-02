"""Training policy admission: immutable arithmetic lock + live adapter identity.

Reuses original lease, relocation, cache and TP readback. Never runs a numerical
replay or synthesizes business responses. Paths in receipts can be relocated;
their original byte digests are what identify the model and activation.
"""
from pathlib import Path
import re
from dependencies import require
from run_package import pin,read,write


def same(a,b):
    return a['sha256']==b['sha256'] and a['bytes']==b['bytes']


def bind_initial_deployment(policy_ref, precision_lock_ref, lane_refs, root):
    """Reissue admission for an unchanged initial adapter on measured new lanes."""
    policy = read(policy_ref)
    old = read(policy['admission_ref'])
    prior = read(old['continuous_activation_ref'])
    require(policy['kind'] == 'branch_initial' and policy['step'] == old['step'] == 0
            and old['status'] == 'published_for_fresh_sampling'
            and old['initial_publication_ref'] == policy['publication_ref']
            and old['artifact_version'] == policy['version']
            and old['assets'] == policy['assets']
            and same(prior['profile_ref'], read(precision_lock_ref)['assets']['profile_ref'])
            and lane_refs, 'expected the original initial policy and sampling profile')
    require(all(read(ref)['activation_depth'] == 0 for ref in lane_refs.values()),
            'initial deployment cannot inherit a switched lane')
    root = Path(root)
    evidence = dict(schema='continuous-training-activation-v1',
                    branch_ref=old['branch_ref'], precision_lock_ref=precision_lock_ref,
                    profile_ref=prior['profile_ref'], lanes=lane_refs)
    # Reject an invalid deployment before writing any immutable receipt.
    verify_activation(old, evidence)
    activation = write(root / 'INITIAL-ACTIVATION.json', evidence)
    admission = write(root / 'INITIAL-ADMISSION.json', dict(old, continuous_activation_ref=activation))
    current = write(root / 'INITIAL-POLICY.json', dict(policy, admission_ref=admission))
    endpoint = write(root / 'INITIAL-ENDPOINTS.json', dict(
        schema='continuous-training-endpoints-v1', fixture=False, passed=True,
        model=policy['model'], policy_version=policy['version'], thinking=False,
        profile_ref=prior['profile_ref'], asset_manifest_ref=policy['asset_manifest_ref'], lanes=lane_refs))
    return current, endpoint


def verify(pub, evidence):
    return verify_activation(pub, read(evidence))


def verify_activation(pub, record):
    from bounded_tp4 import inference_protocol
    binding='branch_ref' if 'branch_ref' in pub else 'checkpoint_ref'
    require(record['schema']=='continuous-training-activation-v1'
            and same(record[binding],pub[binding]),'activation belongs to different policy')
    baseline=read(record['precision_lock_ref'])
    require(baseline['purpose']=='precision_alignment' and baseline['accepted_verdict']['passed'] is True,
            'missing numerical baseline')
    anchor=read(baseline['assets']['activation_ref'])
    prec=read(baseline['assets']['precision_ref'])
    if baseline['schema']=='omni-expanded-precision-v1':
        start=read(baseline['accepted_initial_ref'])
        if binding=='branch_ref':
            require(same(pub[binding],start[binding]) and pub['step']==0 and
                    pub['artifact_version']==start['version'] and pub['assets'][0]==start['assets']['adapter_model.safetensors'],
                    'initial policy differs from measured branch')
        else:
            contract=pub['scientific_contract']
            require(pub['resident_identity']['base']==start['base'] and pub['step']>0
                    and all(contract[k]==start[k] for k in ('training','image','devices','lineage'))
                    and contract['lora_arithmetic']['geometry']=={k:v for k,v in prec['workers'][0]['lora_row_geometry'].items() if k!='source_sha256'}
                    and contract['lora_arithmetic']['source_sha256']==prec['workers'][0]['lora_row_geometry']['source_sha256'],
                    'checkpoint differs from branch training contract')
    else:
        prior=read(baseline['accepted_checkpoint'])
        contract=pub['scientific_contract']
        require(pub['resident_identity']['base']==prior['resident_identity']['base'] and
                all(contract[k]==prior['contract'][k] for k in ('lineage','devices','lora_arithmetic','image','training')),
                'trained model or arithmetic differs from qualified contract')
    require(same(record['profile_ref'],baseline['assets']['profile_ref']),'different sampling profile')
    lanes={}
    for key,ref in record['lanes'].items():
        lane=read(ref)
        require(key==lane['lane'] and re.fullmatch(r'[0-9a-f]{64}',lane['adapter_sha256'])
                and lane['adapter_sha256']==pub['assets'][0]['sha256'],'incorrect active lane')
        act=read(lane['activation_ref']);actual_prec=read(lane['precision_ref']);cache=read(lane['cache_ref'])
        service=act['service_identity']
        require(not act['fixture'] and not act['base'] and act['policy_version']==pub['artifact_version']
                and same(act['weights_ref'],pub['assets'][0]) and same(act['profile_ref'],record['profile_ref'])
                and service['image']==anchor['service_identity']['image'] and len(service['physical_devices'])==4
                and len(set(service['physical_devices']))==4 and service['pid']>0 and service['start_ticks']>0
                and service['source_boot']==act['source_boot'],'active policy or process differs')
        require(actual_prec['actual_device_execution'] is True and actual_prec['workers']==prec['workers']
                and same(actual_prec['rows_ref'],prec['rows_ref']) and same(actual_prec['specification_ref'],prec['specification_ref']),
                'TP runtime arithmetic differs from precision baseline')
        require(cache['kv_cache'] is True and cache['prefix_cache'] is True and cache['reset_succeeded'] is True
                and cache['policy_ref']==act['policy_ref'] and same(cache['precision_ref'],actual_prec['specification_ref']),
                'cache under wrong policy/precision')
        with inference_protocol() as protocol: protocol.readback(act['workers'],act['adapter_id'],act['weights_ref'])
        require(all(w['compared_original_keys']==384 for w in act['workers']),'incomplete adapter')
        if lane['activation_depth']:
            sw=read(lane['switch_ref']);before=read(lane['previous_activation_ref'])
            require(sw['old_removed_from_engine'] is True and sw['cache_reset'] is True and
                    before['service_identity']==service and before['source_boot']==act['source_boot'] and
                    sw['previous_policy_ref']==before['policy_ref'] and sw['old_id']==before['adapter_id']
                    and sw['new_id']==act['adapter_id']!=before['adapter_id'] and same(sw['activation_ref'],lane['activation_ref'])
                    and cache['previous_activation_ref']['sha256']==lane['previous_activation_ref']['sha256'],
                    'switch did not preserve service or replace predecessor')
        lanes[key]=act
    require(bool(lanes),'empty training activation')
    return lanes


def control_post(url,expected,timeout):
    import json
    from urllib.parse import urlsplit
    from urllib.request import ProxyHandler,build_opener,Request
    uri=urlsplit(url)
    require(uri.scheme=='http' and uri.hostname=='127.0.0.1' and uri.path in ('','/'),'owner tunnel required')
    req=Request(url.rstrip('/')+'/_omni/activation',data=b'',method='POST')
    with build_opener(ProxyHandler({})).open(req,timeout=timeout) as response:
        require(response.status==200,'control endpoint rejected activation')
        ack=json.load(response)
    require(ack['version']==expected and ack['adapter_id']>0,'service did not load requested version')
    return ack


def apply_lanes(providers, width, switch):
    """Each service owns its own adapter/cache. Join all before opening rollout."""
    from concurrent.futures import ThreadPoolExecutor
    require(type(width) is int and 1 <= width <= len(providers), 'invalid activation concurrency')
    with ThreadPoolExecutor(max_workers=width) as pool:
        jobs = {name: pool.submit(switch, name, provider) for name, provider in providers.items()}
        return {name: job.result() for name, job in jobs.items()}


def read_lane_receipts(command, container, directory, names):
    import io
    import tarfile
    # One read-only docker exec. Only regular files in the requested roster
    # are consumed, and the original bytes flow into the existing verifier.
    data = command(['docker', 'exec', container, 'tar', '-C', str(directory), '-cf', '-', *names])
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = archive.getmembers()
        require([m.name for m in members] == list(names) and all(m.isfile() for m in members),
                'unexpected service receipt archive')
        return {m.name: archive.extractfile(m).read() for m in members}


def finite_parent_lanes(proof, parent, providers, read_ref=read):
    """The generation already pinned its serving endpoints at reservation."""
    generation=read_ref(proof['generation_ref'])
    refs=proof['parent_endpoints_refs']
    expected={session['endpoint_witness'] for session in generation['capture_sources'].values()}
    require(refs and {ref['sha256'] for ref in refs}==expected
            and len({ref['sha256'] for ref in refs})==len(refs),'wrong registered parent endpoint witnesses')
    lanes={}
    for ref in refs:
        endpoint=read_ref(ref)
        require(endpoint['schema']=='continuous-training-endpoints-v1'
                and endpoint['passed'] is True and endpoint['fixture'] is False
                and endpoint['policy_version']==parent['version'] and endpoint['model']==parent['model']
                and endpoint['thinking'] is False and endpoint['asset_manifest_ref']==parent['asset_manifest_ref'],
                'endpoint did not serve the finite parent policy')
        for name,lane_ref in endpoint['lanes'].items():
            require(lanes.setdefault(name,lane_ref)==lane_ref,'conflicting finite parent lane receipts')
    require(set(lanes)==set(providers)==set(generation['registered_lanes'])==set(proof['registered_lanes']),
            'incomplete finite parent replica set')
    return {name:read_ref(ref) for name,ref in lanes.items()}


def activate(config,state,root,*,replacement=None):
    """Drive only the owner marker and existing service; no calls to generate."""
    import os
    from contextlib import ExitStack
    from formal_rollout import settings,lane_providers,lease_plan,acquire,release,provider_modules,close_tunnel
    from formal_parity import previous_capture,relocate_candidate,relocate_inference_sync,publish_inbox,receipt_bytes
    from publication import validate_publication
    spec,primary=settings(config);providers=lane_providers(config,spec,primary)
    policy=read(state['policy_ref'])
    initial=policy['kind']=='branch_initial'
    finite=False
    if initial:
        branch=read(state['branch_initial_ref'])
        if 'admission_ref' in policy:
            original=read(branch['policy_ref'])
            require(state['step']==0 and state['resume_ref'] is None and
                    {k:v for k,v in policy.items() if k not in ('admission_ref','asset_manifest_ref')}==original,
                    'admitted initial policy differs from branch')
            admitted=read(policy['admission_ref'])
            evidence=admitted['continuous_activation_ref']
            require(admitted['branch_ref']==state['branch_initial_ref'] and
                    read(evidence)['precision_lock_ref']==spec['continuous_training']['precision_lock_ref'] and
                    set(read(evidence)['lanes'])==set(providers) and
                    read(policy['asset_manifest_ref'])==dict(status='CLOSED_IMMUTABLE',assets=policy['assets'],
                                                            publication_ref=policy['publication_ref']),
                    'restored admission differs from original training configuration')
            verify(admitted,evidence)
            return state['policy_ref']
        require(state['step']==0 and state['resume_ref'] is None and state['policy_ref']==branch['policy_ref'],
                'unexpected expanded initial policy')
        pub=dict(schema='expanded-training-publication-v1',branch_ref=state['branch_initial_ref'],
                 initial_publication_ref=policy['publication_ref'],step=0,
                 artifact_version=policy['artifact_version'],assets=policy['assets'])
    else:
        pub=validate_publication(policy['publication_ref'],verify_parity=False)
        finite=pub['scientific_contract'].get('schema')=='finite-package-optimizer-v1'
        if finite:
            # The fit is a proposal. A queue marker or a new LoRA digest is not a
            # gain decision. Read immutable evidence before acquiring or touching any lane.
            from finite_decision import decide
            boundary_ref=state.get('finite_boundary_evidence_ref') or config.get('finite_boundary_evidence_ref')
            require(boundary_ref is not None,'finite candidate has no closed adoption evidence')
            proof=read(boundary_ref)
            require(proof['acceptance_roster_ref']==config['finite_acceptance_roster_ref'],
                    'finite boundary used an unregistered evaluation population')
            archive=read(proof['archive_complete_ref'])
            require(archive['intent']['acceptance_ref']==config['archive']['acceptance_ref']
                    and Path(proof['archive_complete_ref']['path']).parent.parent==
                    Path(config['archive']['root'])/'archives'/config['run_id'],
                    'finite candidate archive is not bound to the accepted client and run')
            verdict=decide(pub,proof,read)
            finite_decision=write(root/'FINITE-DECISION.json',dict(verdict,evidence_ref=boundary_ref))
            require(verdict['status']=='accepted','finite candidate held; existing serving policy unchanged')
    opts=spec['continuous_training']
    require(not os.environ.get('OMNI_TIMESHARED_ROLLOUT_REF') and
            opts['protocol']=='apply-local-marker-v1' and spec['ssh']['target']==primary['host'],
            'continuous rollout requires dedicated resident provider')
    require(pub['step']==state['step'] and (initial or pub['checkpoint_ref']==state['resume_ref']),'wrong actor publication')
    first=initial or (not finite and state['resume_ref']==config.get('initial_resume_ref'))
    policy_anchor={'branch_ref':pub['branch_ref']} if initial else {'checkpoint_ref':pub['checkpoint_ref']}
    from session_lease import enabled,get,boundary
    session=get(config) if enabled(config) else None
    if finite:
        parent=read(proof['parent_policy_ref'])
        require(replacement is None and proof['parent_policy_ref']['sha256']==pub['scientific_contract']['anchor']
                and state['step']>parent['step'] and pub['artifact_version']!=parent['version'],
                'finite switch requires a distinct successor to the registered active predecessor')
        before=finite_parent_lanes(proof,parent,providers)
    elif replacement:
        require(not first and replacement['iteration_ref']==pin(config['_path']) and
                replacement['checkpoint_ref']==state['resume_ref'] and replacement['providers']==spec['provider_refs'],
                'replacement does not match the committed transition')
        capture=previous_capture(state,session_ref=replacement['previous_session_ref'])
        prior_lanes=read(capture['endpoint_witness_ref'])['lanes']
        before={k:read(p['initial_lane_ref']) for k,p in providers.items()}
        for k,lane in before.items():
            old=read(read(prior_lanes[k])['activation_ref'])
            new=read(lane['activation_ref'])
            require(old['policy_version']==new['policy_version'] and same(old['weights_ref'],new['weights_ref'])
                    and old['service_identity']!=new['service_identity'], 'replacement policy differs from previous rollout')
    else:
        capture=None if first else previous_capture(state,session_ref=pin(session['root']/'REMOTE-LEASE.json') if session else None)
        before={k:read(p['initial_lane_ref'] if first else read(capture['endpoint_witness_ref'])['lanes'][k])
                for k,p in providers.items()}
    active={k:read(v['activation_ref']) for k,v in before.items()}
    if finite:
        require(all(a['policy_version']==parent['version'] and same(a['weights_ref'],parent['assets'][0])
                        for a in active.values()),'wrong active parent policy or replica set')
    root.mkdir(parents=True,exist_ok=True); fence=root/'lease';closed=root/'ACTIVATIONS-CLOSED.json'
    if session:remote,ready,service=(session[k] for k in ('remote','ready','service'))
    else:
        remote,ready,service=lease_plan(config,primary,fence,config['run_id']+'-publish-'+str(state['step']),
            policy_anchor)
    verified = None
    if not closed.exists():
        if not session:acquire(fence,remote,primary,ready,service)
        if not first:
            inbox=Path(service['policy_overlay']['update_mount']);target=inbox/f"{config['run_id']}-step-{state['step']}"
            require(all(read(p['service_config'])['policy_overlay']['update_mount']==str(inbox) for p in providers.values())
                    and all(a['policy_ref']==active[primary['lane']]['policy_ref'] for a in active.values()),
                    'provider inbox or active policy differs')
            prior=active[primary['lane']]['policy_ref']
            if finite:
                checkout=root/'adapter-sync'
                successor=relocate_inference_sync(policy,pub,verdict,prior,parent['version'],checkout,target)
                predecessor_step=parent['step']
                wire_format='raw_members_v1'
            else:
                checkout=root/'adapter-input'
                successor=relocate_candidate(state['policy_ref'],checkout,target)
                predecessor_step=state['step']-1
                wire_format='json_base64'
            if not (root/'MARKER.json').exists():
                write(root/'MARKER.json',publish_inbox(remote,service,checkout,target,prior,successor,predecessor_step,
                                                       session=session,wire_format=wire_format))
        width = opts.get('activation_concurrency', 1)
        # provider_modules temporarily binds process-wide imports. Enter it
        # once on the calling thread, and open all tunnels before sending POST.
        with provider_modules() as (lease,module,_,_), ExitStack() as stack:
            for name, p in providers.items():
                work = root/name
                work.mkdir(exist_ok=True)
                tunnel = module.tunnel(dict(provider=p,remote_provider_guard=remote),work)
                stack.callback(close_tunnel,tunnel)

            def switch(name, p):
                work = root/name
                ready = read(p['service_ready'])
                ack = control_post(f"http://127.0.0.1:{p['local_port']}",pub['artifact_version'],spec['drain_timeout_seconds'])
                advertised=Path(ack['activation_ref']['path'])
                digest=pub['assets'][0]['sha256'];base=Path(p['live_receipt_paths']['activation_ref']).parent
                expected=base if first else base/'updates'/digest
                require(advertised==expected/'ACTIVATION.json' and ack['service_identity']==active[name]['service_identity'],
                        'activation reply from wrong path/process')
                lane=dict(lane=name,activation_depth=0 if first else before[name].get('activation_depth',0)+1,
                          adapter_sha256=digest)
                files={'activation_ref':'ACTIVATION.json','precision_ref':'PRECISION.json','cache_ref':'CACHE-POLICY.json'}
                if not first:
                    files['switch_ref']='SWITCHED.json';lane['previous_activation_ref']=before[name]['activation_ref']
                def command(args):
                    return lease.command(remote, args, capture_output=True).stdout
                receipts = read_lane_receipts(command, ready['container_id'], expected, files.values())
                for role, file in files.items():
                    lane[role] = receipt_bytes(work/file, receipts[file])
                actual=read(lane['activation_ref'])
                require(same(lane['activation_ref'],ack['activation_ref']) and actual['adapter_id']==ack['adapter_id']
                        and actual['policy_ref']==(active[name]['policy_ref'] if first else successor)
                        and actual['service_identity']==ack['service_identity'],'remote activation receipt differs')
                return write(work/'LANE.json',lane)

            lanes = apply_lanes(providers, width, switch)
        evidence=write(root/'ACTIVATIONS.json',dict(schema='continuous-training-activation-v1',
            precision_lock_ref=opts['precision_lock_ref'],**policy_anchor,
            profile_ref=read(opts['precision_lock_ref'])['assets']['profile_ref'],lanes=lanes))
        verify(pub,evidence)
        verified = evidence
        write(closed,dict(terminal_verified=True,unknown_requests=0,activation_ref=evidence))
    terminal=read(closed)
    if session:
        write(root/'SESSION-BOUNDARY.json',boundary(config,terminal))
    else:
        receipt=root/'RELEASED.json'
        if not receipt.exists():
            write(receipt,release(fence,remote,service,terminal,spec['drain_timeout_seconds']))
        released=read(receipt)
        owner=read(remote['config'])['owner']
        require(released['status']=='released' and released['owner']==owner and
                released['terminal']==dict(terminal,owner=owner),'wrong closed activation lease')
    evidence=terminal['activation_ref']
    require(read(evidence)['precision_lock_ref']==opts['precision_lock_ref'],'precision release changed')
    if evidence != verified:
        verify(pub,evidence)
    clean={k:v for k,v in pub.items() if k not in ('bounded_tp4_ref','updated_rcp_ref','runtime_ref')}
    if finite:
        clean['finite_decision_ref']=finite_decision
    new=write(root/'POLICY-PUBLISHED.json',dict(clean,status='published_for_fresh_sampling',continuous_activation_ref=evidence))
    if initial:
        manifest=write(root/'ASSETS.json',dict(status='CLOSED_IMMUTABLE',assets=policy['assets'],publication_ref=policy['publication_ref']))
        return write(root/'POLICY.json',dict(policy,admission_ref=new,asset_manifest_ref=manifest))
    if finite:
        manifest=write(root/'ASSETS.json',dict(status='CLOSED_IMMUTABLE',assets=policy['assets'],publication_ref=new))
        return write(root/'POLICY.json',dict(policy,publication_ref=new,asset_manifest_ref=manifest))
    return write(root/'POLICY.json',dict(policy,publication_ref=new))
