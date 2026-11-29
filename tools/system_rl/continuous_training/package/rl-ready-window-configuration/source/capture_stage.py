"""Run the original fresh generation on the configured producer."""
from pathlib import Path
import copy
import sys
import types
from contextlib import contextmanager
from dependencies import ROOT,require,load
from run_package import read,pin,write


def current_boot():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()


def finite_placement(spec):
    if spec is None:
        return
    require(set(spec)=={'producer_boot','registration_root','source','run','stream','wait_seconds','poll_seconds'}
            and all(isinstance(spec[k],str) and spec[k] for k in ('producer_boot','registration_root','source','run','stream'))
            and all(type(spec[k]) in (int,float) for k in ('wait_seconds','poll_seconds'))
            and 0<spec['poll_seconds']<=spec['wait_seconds']<float('inf'),
            'invalid finite capture placement')
    registration=Path(spec['registration_root'])
    require(registration.is_absolute() and registration==registration.resolve() and
            spec['producer_boot']==current_boot(),'finite capture is on the wrong producer boot or registration path')


def finite_admission(spec,root):
    """Read only the immutable reservation, not raw calls or training payloads."""
    import hashlib
    import json
    finite_placement(spec)
    out=Path(spec['registration_root'])
    members=[out/'GENERATION.json',out/'REGISTERED.json',
             *(root/name for name in ('INPUT.json','SELECTED.json','RESERVED-CLOCK.json','RUN-BOOT.json'))]
    require(all(p.is_file() and p==p.resolve() for p in members),'missing or redirected finite capture member')
    generation=read(pin(out/'GENERATION.json'))
    registration=read(pin(out/'REGISTERED.json'))
    digest=hashlib.sha256(json.dumps(generation,sort_keys=True,separators=(',',':'),ensure_ascii=False,
                                     allow_nan=False).encode()).hexdigest()
    local={name:pin(root/name) for name in ('INPUT.json','SELECTED.json','RESERVED-CLOCK.json','RUN-BOOT.json')}
    source=generation['capture_sources'][spec['source']]
    require(registration['generation']==digest and generation['purpose']=='fresh_generation' and
            generation['run']==spec['run'] and generation['stream']==spec['stream'] and
            registration['capture_admissions'][spec['source']]==local and
            source['boot_id']==read(local['RUN-BOOT.json'])['boot_id']==spec['producer_boot'] and
            source['run_id']==read(local['SELECTED.json'])['version'] and
            source['endpoint_witness']==read(local['INPUT.json'])['capture']['endpoint_policy_ref']['sha256'],
            'finite registration differs from the current local reservation')


def prepare_bounded(config_ref,root):
    """Commit the original prepare receipt before a lane can be admitted."""
    prepared=root.parent/'PREPARED.json'
    if not prepared.exists():
        result=bounded(config_ref,root,'prepare')
        require(result['can_dispatch'] is True,'capture preparation incomplete')
        return write(prepared,dict(source=config_ref,input=pin(root/'INPUT.json'),selected=pin(root/'SELECTED.json'),
                                    **{k:result[k] for k in ('annotation_batch_ref',) if k in result}))
    ref=pin(prepared)
    prior=read(ref)
    require(prior['source']==config_ref and prior['input']==pin(root/'INPUT.json') and
            prior['selected']==pin(root/'SELECTED.json'),'existing prepare receipt differs')
    return ref


@contextmanager
def lane_capacity(root, runtime, mode):
    """Reuse the qualified mount identity during this lane; space is always live."""
    import os
    import subprocess
    if mode is None:
        yield None
        return
    require(set(mode)=={'mode','validator_sha256'} and mode['mode']=='live_space_pinned_mount_v1'
            and pin(runtime.__file__)['sha256']==mode['validator_sha256'],'unqualified lane storage validator')
    def mount(fd):
        with open('/proc/self/fdinfo/'+str(fd)) as f:
            ids=[int(line.split()[1]) for line in f if line.startswith('mnt_id:')]
        if len(ids)!=1:raise ValueError('cannot identify open mount')
        return ids[0],os.fstat(fd).st_dev
    original=runtime.capacity
    rootfd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
    try:
        key=mount(rootfd)
        # Keep an fd open until the lane ends, so its mount ID cannot be recycled.
        mid,kind=subprocess.check_output(['findmnt','-n','-o','ID,FSTYPE','-T',str(root)],text=True).split()
        require(int(mid)==key[0] and kind in ('ext4','xfs','btrfs'),'capture root is not the expected local mount')
        stats=dict(mount_probes=1,live_checks=0,other_mount_checks=0)
        def capacity(path,budget=0):
            fd=os.open(path,os.O_RDONLY|os.O_DIRECTORY)
            try:
                if mount(fd)!=key:
                    stats['other_mount_checks']+=1
                    return original(path,budget)
                v=os.fstatvfs(fd);stats['live_checks']+=1
                reserve=max(20*1024**3,int(v.f_blocks*v.f_frsize*.1))
                free=v.f_bavail*v.f_frsize
                require(free>=reserve+budget and v.f_files and v.f_favail/v.f_files>=.05,
                        'capacity/inode budget unavailable')
                return dict(filesystem=kind,free_bytes=free,reserve_bytes=reserve,budget_bytes=budget,
                            inode_free_fraction=v.f_favail/v.f_files)
            finally:os.close(fd)
        runtime.capacity=capacity
        try:yield stats
        finally:runtime.capacity=original
    finally:os.close(rootfd)


def generate(request_ref,context):
    from fresh_adapter import scope
    source=read(read(request_ref)['input_ref'])
    if source.get('prepare_mode')=='domain_boundary_acquisition':
        from boundary_acquisition import generate as boundary_generate
        return boundary_generate(request_ref,context)
    with scope() as cohort:return _generate(request_ref,context,cohort)


def _generate(request_ref,context,cohort):
    request=read(request_ref);config=copy.deepcopy(read(request['input_ref']));root=Path(request['output_root'])/'cohort'
    if config.get('formal_startup'):
        require(config.get('diagnostic_evidence_only', {}).get('trainable') is False
                and config.get('prepare_mode') == 'finite_diagnostic_capture',
                'formal startup can only produce diagnostic evidence before full TRAIN screen')
    sys.path.insert(0,str(ROOT/'fresh-cohort-successor'))
    from fresh_adapter import policy as configure_policy
    configure_policy(load(ROOT/'fresh-cohort-successor/policy.py','policy'),allow_candidate_parity=request.get('extra',{}).get('purpose')=='updated_parity')
    config.update(output_root=str(root),cohort_id='dp8-'+request_ref['sha256'][:20])
    config['native']['attempt_id']=config['cohort_id']
    config['policy']['runtime_evidence_ref']=request['endpoint_witness_ref']
    config['capture']['endpoint_policy_ref']=request['endpoint_witness_ref']
    config['resources']['rank']=context['rank'];config['lease_fence']=context['lease_fence']
    config['authorization']=dict(config['authorization'],model_calls=True,native_training=False)
    # Source bytes remain pinned; index writes belong to this host's hot stage.
    from runtime_builder import bind_official_source
    require(config['capture'].get('official_source_config_ref'), 'prepared official source binding required')
    bind_official_source(config, root)
    # Original CaptureLease/DirectHTTP/ContactFence owns every actual request.
    from execution import CaptureLease
    cohort.prepare(config,root)
    capture=load(ROOT/'fresh-cohort-successor/cohort_capture.py','dp8_original_capture')
    with CaptureLease(config,root) as lease:
        from logits_scope import selected
        execution=read(context['execution_ref'])
        observation=selected(read(execution['owner_config_ref']),request)
        if observation is not None and 'selection' in observation:
            from logits_selection import bind_lease
            bind_lease(lease,observation,context)
        capture.capture(config,root,execution_enabled=True,lease=lease)
    return generation_result(root, request['endpoint_witness_ref'])


def generation_result(root, witness):
    pending=pin(root/'NATIVE.pending.disabled.json')
    closed=pin(root/'GENERATION-CLOSED.json')
    inventory=write(root/'GENERATION-INVENTORY.json',dict(closed=True,cohort_root=str(root),
        generation_closed_ref=closed,
        files={str(p.relative_to(root)):pin(p) for child in root.iterdir()
               if child.name not in ('environment','GENERATION-INVENTORY.json')
               for p in (child.rglob('*') if child.is_dir() else [child]) if p.is_file()}))
    return dict(endpoint_witness_ref=witness,input_ref=pin(root/'INPUT.json'),pending_capture_ref=pending,generation_inventory_ref=inventory,generation_closed_ref=closed)


def execute(request_ref):
    from rollout_owner import execute as owner
    return owner(request_ref=request_ref)


def check_lane_route(config, lane):
    """Check the same local tunnel the sampling client will use, before a POST intent."""
    from urllib.parse import urlsplit, urlunsplit
    from urllib.request import ProxyHandler, build_opener

    route = urlsplit(config['capture']['lane_transports'][lane]['local_endpoint'])
    require(route.scheme == 'http' and route.hostname in ('127.0.0.1', '::1')
            and route.port and not (route.username or route.password or route.query or route.fragment)
            and route.path == '/v1/chat/completions', 'invalid local TP4 route for ' + lane)
    health = urlunsplit((route.scheme, route.netloc, '/health', '', ''))
    with build_opener(ProxyHandler({})).open(health, timeout=5) as reply:
        require(reply.status == 200 and reply.geturl() == health, 'TP4 route not ready: ' + lane)


def bounded(config_ref, root, operation, draw_index=None, lane=None):
    """Run a configured window through the existing TP4 lanes."""
    from fresh_adapter import scope
    from runtime_builder import bind_official_source
    import fcntl
    root=Path(root)
    require(root.is_dir(),'preconfigured local hot root required')
    config=read(config_ref)
    finite_placement(config.get('finite_capture'))
    formal=config['prepare_mode']=='full_train_screen'
    require((config['prepare_mode']=='bounded_train_probe' or
             (formal and config.get('sampled_window_ref')))
            and config['capture']['lanes']
            and config['output_root']==str(root),
            'explicit TP4 capture configuration required')
    with scope() as cohort:
        from cohort_io import environment, imports
        from execution import CaptureLease
        import cohort_capture as capture
        environment(root/'environment')
        lanes=config['capture']['lanes']
        if operation=='lane':
            if formal:
                require(draw_index is None and lane in lanes,'select a configured TP4 lane')
            else:
                require(lane is None and type(draw_index) is int and
                        0<=draw_index<len(lanes),'invalid bounded draw lane')
                lane=lanes[draw_index]
        else:
            require(lane is None and draw_index is None,'lane is only valid for collection')
        with (root/'COHORT.guard').open('a') as stream:
            shared=operation=='lane'
            fcntl.flock(stream,(fcntl.LOCK_SH if shared else fcntl.LOCK_EX)|fcntl.LOCK_NB)
            if operation=='prepare':
                from runtime_builder import model_padding_id
                if not formal:
                    with imports([ROOT/'collection-dispatch-integration/production-pipeline-next-version-v1']):
                        from bounded_train_probe import install
                        install(cohort)
                bind_official_source(config,root)
                consumer=read(config['consumer_config_ref'])
                consumer['pad_token_id']=model_padding_id(Path(config['native']['model_path']))
                config['consumer_config_ref']=write(root/'CAPTURE-CONSUMER.json',consumer)
                plan,_,_=cohort.prepare(config,root)
                from official import sources, annotation
                result=dict(prepared=len(plan['draws']),can_dispatch=True)
                static_rows=None
                if config['capture'].get('static_supply_ref'):
                    from transition_static_inputs import for_window
                    static_rows=for_window(config,plan)
                if static_rows is not None:
                    result['annotation_batch_ref']=write(root/'ANNOTATION-BATCH.json',dict(
                        selected_ref=pin(root/'SELECTED.json'),source_ref=config['capture']['official_source_config_ref'],
                        rows=[entry['annotation'] for entry in static_rows]))
                else:
                    with sources(config) as (official,_):
                        if formal and config['sampling'].get('node')=='P':
                            rows=[annotation(draw,official) for draw in plan['draws']]
                            result['annotation_batch_ref']=write(root/'ANNOTATION-BATCH.json', dict(
                                selected_ref=pin(root/'SELECTED.json'),
                                source_ref=config['capture']['official_source_config_ref'], rows=rows))
                        else:
                            for draw in plan['draws']:annotation(draw,official)
                write(root/'RUN-BOOT.json',dict(boot_id=current_boot()))
                return result
            config=read(root/'INPUT.json')
            plan=read(root/'SELECTED.json')
            if config.get('finite_capture') is not None:
                finite_admission(config['finite_capture'],root)
            if operation=='lane':
                # Keep the original numeric lane guard inode for both modes.
                with (root/f'lane-{lanes.index(lane)}.guard').open('a') as lane_lock:
                    fcntl.flock(lane_lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
                    from cohort_io import ACL
                    import time
                    with imports([ACL]):
                        import sync_runtime
                    require(Path(sync_runtime.__file__).resolve()==(ACL/'sync_runtime.py').resolve(),'different capture storage runtime')
                    with lane_capacity(root,sync_runtime,config['capture'].get('lane_storage')) as stats:
                        with CaptureLease(config,root) as lease:
                            check_lane_route(config,lane)
                            result=capture.capture(config,root,execution_enabled=True,lease=lease,
                                                   draw_index=draw_index,lane=lane if formal else None)
                    if stats is not None:
                        write(root.parent/'lease'/lane/('CAPACITY-'+str(time.time_ns())+'.json'),
                              dict(stats,config=config_ref,lane=lane,source=pin(__file__)))
                    return result
            require(operation=='close','unknown bounded capture operation')
            capture.close_generation(root,plan)
            return generation_result(root,config['policy']['runtime_evidence_ref'])


if __name__=='__main__':
    import argparse
    import json
    cli=argparse.ArgumentParser()
    cli.add_argument('--config',required=True)
    cli.add_argument('--output',type=Path,required=True)
    cli.add_argument('--operation',choices=('prepare','lane','close'),required=True)
    route=cli.add_mutually_exclusive_group()
    route.add_argument('--draw-index',type=int)
    route.add_argument('--lane')
    args=cli.parse_args()
    if args.operation=='prepare' and read(pin(args.config)).get('finite_capture') is not None:
        require(args.draw_index is None and args.lane is None,'lane is only valid for collection')
        print(json.dumps(prepare_bounded(pin(args.config),args.output)))
    else:
        print(json.dumps(bounded(pin(args.config),args.output,args.operation,args.draw_index,args.lane)))
