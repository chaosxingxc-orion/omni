"""CPU checks for the original capture admission, transport and package role."""
import argparse
import importlib
import json
from pathlib import Path
import tempfile
from unittest.mock import patch

from capture_stage import finite_admission, current_boot, prepare_bounded
from compile_fresh_generation import capture_admissions, resolved_sessions, release_ref
from finite_groups import identity
from package_flow import put


def rejects(callback, message):
    try:
        callback()
    except ValueError as exc:
        assert message in str(exc), str(exc)
    else:
        raise AssertionError(message)


def fixtures(base):
    root=base/'window/cohort';root.mkdir(parents=True)
    reg=base/'registration';reg.mkdir()
    boot=current_boot()
    placement=dict(producer_boot=boot,registration_root=str(reg),source='P',run='trial',stream='mixed',
                   wait_seconds=5,poll_seconds=.1)
    endpoint=dict(sha256='a'*64)
    put(root/'RUN-BOOT.json',dict(boot_id=boot))
    put(root/'INPUT.json',dict(finite_capture=placement,capture=dict(endpoint_policy_ref=endpoint)))
    put(root/'SELECTED.json',dict(version='native-run'))
    put(root/'RESERVED-CLOCK.json',dict(groups={}))
    source=release_ref(root/'INPUT.json')
    put(root.parent/'PREPARED.json',dict(source=source,input=source,selected=release_ref(root/'SELECTED.json')))
    assert prepare_bounded(source,root)==release_ref(root.parent/'PREPARED.json')
    spec=dict(run='trial',stream='mixed',capture_sessions={'P':dict(capture_root=str(root),boot_id=boot,lanes=['a'])})
    plan=dict(spec,capture_sessions=resolved_sessions(spec['capture_sessions']))
    admissions=capture_admissions(plan,reg)
    bindings={}
    g=dict(run='trial',stream='mixed',purpose='fresh_generation',source_digest=identity(bindings),
           capture_sources={'P':dict(boot_id=boot,run_id='native-run',endpoint_witness=endpoint['sha256'])})
    provenance={'fixture':True}
    received=dict(generation=identity(g),capture_admissions=admissions,plan=identity(spec),provenance=provenance)
    put(reg/'SOURCE-BINDINGS.json',bindings)
    put(reg/'GENERATION.json',g)
    put(reg/'REGISTERED.json',received)
    return root,reg,placement,spec,provenance


def run(base):
    root,reg,placement,spec,_=fixtures(base)
    finite_admission(placement,root)
    rejects(lambda:finite_admission(dict(placement,producer_boot='old-boot'),root),'producer boot')
    rejects(lambda:finite_admission(dict(placement,run='another'),root),'current local reservation')
    rejects(lambda:capture_admissions(dict(spec,capture_sessions=resolved_sessions(spec['capture_sessions'])),
                                     reg,boot='other-host'),'configured producer boot')
    (root/'RESERVED-CLOCK.json').write_text('{"groups": {"anything": 1}}')
    rejects(lambda:finite_admission(placement,root),'current local reservation')
    return dict(boot=current_boot(),checked=('same_boot', 'old_boot', 'wrong_run', 'wrong_compile_boot', 'changed_clock',
                                             'prepare_reuse'),model_calls=0)


def mailbox(base, *, blocked):
    from formal_rollout import produce
    from run_package import write
    from iteration import rollout_output_root
    base.mkdir()
    root=base/'run';archive=base/'archive';archive.mkdir()
    boot=current_boot()
    placement=dict(producer_boot=boot,registration_root=str(base/'reg'),source='p',run='mixed',stream='v1',
                   wait_seconds=5,poll_seconds=.1)
    cfg=dict(run_id='mixed',output_root=str(root),client_storage_bytes=0,budget=dict(total_tokens=70),
             formal_rollout=dict(continuous_training=True))
    rows={name:dict(sequence=n,input_ref={'test':name},endpoint_ref={'test':n}) for n,name in enumerate(('p','s1'),1)}
    sessions={name:dict(capture_root=str(Path(rollout_output_root(cfg,row['sequence'],'capture'))/'cohort'))
              for name,row in rows.items()}
    xp=dict(schema='finite-experiment-v1',capture_placement=placement,capture_requests=rows,
            producer_plan=dict(run='mixed',stream='v1',output_root=placement['registration_root'],
                               capture_sessions=sessions,policy_ref={'test':'policy'}),
            consumer=dict(archive_root=str(archive)),
            roles=dict(archive=dict(archive_root=str(archive),archive_workload_bytes=2**56 if blocked else 0)))
    paths=[p['path'] for p in (write(base/'iteration.json',cfg),write(base/'experiment.json',xp),
                              write(base/'site.json',dict(schema='jev-local-macros-v1',macros={})))]
    trace=[];issued=set()
    def stage(config,sequence,kind,input_ref,policy_ref,witness):
        trace.append(('intent',sequence))
        return dict(config_ref=release_ref(Path(config['_path'])),input_ref=input_ref,policy_ref=policy_ref,
                    endpoint_witness_ref=witness,output_root=rollout_output_root(config,sequence,kind),
                    budget=dict(tokens_upper=25),usage_before=dict(cost_units=10))
    def prep(config,ref,req,out,*,prepare_only):
        assert prepare_only and len(list(root.glob('mailbox/*/REQUEST.json')))==2
        trace.append(('prepare',req['endpoint_witness_ref']['test']))
    def send(config,root,sequence,stage,input_ref,policy_ref,witness):
        assert trace.count(('prepare',1))==trace.count(('prepare',2))
        marker=root/'mailbox'/f'{sequence:04d}-capture/REQUEST.json'
        assert marker.is_file()
        if sequence not in issued:
            issued.add(sequence);trace.append(('dispatch',sequence))
            write(marker.with_name('RESPONSE.json'),dict(complete=True))
    with patch('iteration.stage_request',stage),patch('iteration.request',send),patch('formal_rollout.capture',prep):
        assert produce(*paths,prepare_only=True)==dict(prepared=2,dispatch=False)
        if blocked:
            rejects(lambda:produce(*paths),'archive reserve insufficient')
            assert not issued
        else:
            first=produce(*paths)
            assert produce(*paths)==first and issued=={1,2}
    assert trace[:4]==[('intent',1),('intent',2),('prepare',1),('prepare',2)]
    assert sum(x[0]=='intent' for x in trace)==2


def installed_release(root, processor):
    from dependencies import local_path
    from release_completion import pin, require_closed_release
    from package_inputs import configured_processor
    root=root.resolve()
    assert require_closed_release(root)['persistence_receipt']
    tree=root/'tree'; impl=tree/'parents/jev-system-rl/implementation'
    assembly=json.loads((root/'ASSEMBLY.json').read_bytes())
    for name, claim in assembly['final_owner_assertions'].items():
        assert (tree/name).resolve().is_relative_to(tree) and pin(tree/name)==claim['actual']
    for directory,names in ((impl,('formal_rollout','capture_stage','iteration','budget_counts',
                                  'capture_protocol','cohort_capture','transition_static_inputs')),
                            (impl.parent/'offline-policy-design',('package_roles','compile_fresh_generation','package_inputs'))):
        for name in names:
            assert Path(importlib.import_module(name).__file__).resolve()==directory/(name+'.py')
    from multimodal_jev import local_config
    resolver=tree/'jev/src/multimodal_jev/local_config.py'
    refs=[r for r in json.loads((impl/'SOURCE-PINS.json').read_bytes())['sources']
          if r['path'].endswith('/multimodal_jev/local_config.py')]
    ref,=refs
    assert Path(local_config.__file__).resolve()==resolver==local_path(ref['path'])
    assert dict(pin(resolver),path=ref['path'])==ref
    from formal_rollout import provider_modules
    with provider_modules() as modules:
        assert all(Path(m.__file__).resolve().is_relative_to(tree) for m in modules)
    import sys
    import transformers.utils as utils
    import transformers.utils.import_utils as import_utils
    probes=(utils.is_torch_npu_available,import_utils.is_torch_npu_available)
    assert all(callable(op) for op in configured_processor(processor))
    assert probes==(utils.is_torch_npu_available,import_utils.is_torch_npu_available)
    assert 'torch_npu' not in sys.modules, 'CPU package role imported the NPU backend'
    return dict(owners=len(assembly['final_owner_assertions']),cpu_processor=True,model_calls=0)


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('--retain-fixture',type=Path)
    p.add_argument('--release',type=Path);p.add_argument('--model-processor',type=Path)
    a=p.parse_args()
    if bool(a.release)!=bool(a.model_processor):p.error('--release and --model-processor must be supplied together')
    with tempfile.TemporaryDirectory() as temp:
        base=Path(temp)
        report=run(base)
        mailbox(base/'positive',blocked=False)
        mailbox(base/'blocked',blocked=True)
        if a.release:report['installed_release']=installed_release(a.release,a.model_processor)
        print(json.dumps(dict(report,mailbox=['prepare_all_before_dispatch','same_intents_on_restart','low_archive_blocks_dispatch'])))
    if a.retain_fixture:fixtures(a.retain_fixture)
