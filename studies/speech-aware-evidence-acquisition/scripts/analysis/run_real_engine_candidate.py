"""Run one registered real workload using shared campaign/lease/checkpoints.

The host launches this once in a detached formal container. No auto-retry,
synthetic request path, alternate gate, or historical response injection exists.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import sys
import time

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'src'))


def measured_stage(stage, spec, operation, *args, **kwargs):
    """Passive coarse timing in normal/debug mode; native inputs stay unchanged.

    Intervals include their nested work and must not be summed with child spans.
    The existing timing sink controls opt-in, identity and error durability.
    """
    from speech_aware_evidence_acquisition.core.stage_timing import measure
    measured = measure('candidate_' + stage, lambda *a, **kw: {
        'run_id': spec['run_id'], 'attempt_id': spec['attempt_id']})(operation)
    return measured(*args, **kwargs)


def assert_campaign_success(result, run_id):
    if result.get('pending') or result.get('completed') != [run_id]:
        raise RuntimeError('shared campaign did not complete the candidate')
    states = result.get('states', {})
    state = states.get(run_id, {})
    if state.get('state') != 'scored':
        raise RuntimeError('candidate generation completed but finalization failed: ' + str(state))


def generation_release_document(runtime, *, candidate, spec, commit, rows, elapsed):
    """Bind a scheduling event to sealed bytes; this is not a scoring verdict.

    Called only by the campaign after its generation lease context exits.
    Consumers must still acquire their own lease and satisfy scientific gates.
    """
    if (runtime.run_id, runtime.attempt_id) != (spec['run_id'], spec['attempt_id']):
        raise ValueError('generation release identity differs from candidate')
    seal = runtime.receipts.require('seal')
    if runtime.receipts.has('score'):
        raise ValueError('generation release must precede scoring')
    # Pin immutable inputs, not the mutable run manifest or growing stage ledger.
    pins = {}
    result_kind = seal.get('finalize', {}).get('result_kind')
    artifact = result_kind == 'artifact'
    node = result_kind == 'node'
    for key in (() if artifact or node else ('generation_manifest', 'score_ledger_cells', 'score_jobs')):
        path = Path(seal[key + '_path'])
        with path.open('rb') as handle:
            actual = hashlib.file_digest(handle, 'sha256').hexdigest()
        if actual != seal[key + '_sha256']:
            raise ValueError('generation release sealed input changed: ' + key)
        pins[key] = {'path': str(path), 'sha256': actual}
    document = {
        'schema': ('saea-artifact-generation-released-v1' if artifact else
                   'saea-node-generation-released-v1' if node else 'saea-generation-released-v1'),
        'candidate': candidate, 'run_id': runtime.run_id,
        'attempt_id': runtime.attempt_id, 'study_commit': commit,
        'profile': spec['profile'], 'service_session': spec['service_session'],
        'rows': rows, 'released_at_unix': time.time(),
        'campaign_seconds_to_release': elapsed,
        'generation_sealed': True, 'generation_lease_released': True,
        'scoring_complete': False, 'artifacts': pins,
        'seal_receipt': dict(seal),
        'consumer_requires_own_lease_and_readiness': True,
    }
    if artifact or node:
        import importlib.util
        from speech_aware_evidence_acquisition.core.bundle import verify_bundle
        manifest_path = Path(seal['manifest_path'])
        verified = verify_bundle(manifest_path)
        if node and (verified.attempt_state != 'FINALIZED' or verified.manifest.get('result_kind') != 'node'):
            raise ValueError('node release requires the sealed finalized node bundle')
        if artifact and verified.attempt_state != 'FINALIZED':
            raise ValueError('artifact release requires verified finalized bundle')
        helper_path = ROOT.parents[1]/'scripts/npu/generation_release_handoff.py'
        module_spec = importlib.util.spec_from_file_location('artifact_handoff', helper_path)
        helper = importlib.util.module_from_spec(module_spec); module_spec.loader.exec_module(helper)
        expected = {key: document[key] for key in
                    ('candidate', 'run_id', 'attempt_id', 'study_commit', 'profile', 'service_session', 'rows')}
        paths = helper.release_paths(document, data=runtime._data_root, expected=expected)
        for key, path in paths.items():
            if path.is_symlink() or not path.is_file():
                raise ValueError('regular sealed artifact required')
            with path.open('rb') as handle:
                digest = hashlib.file_digest(handle, 'sha256').hexdigest()
            pins[key] = {'path': str(path), 'sha256': digest}
        # Validate the exact new event before its caller publishes it durably.
        helper.verify_release_document(document, data=runtime._data_root, expected=expected)
    return document


def recovery_options(cell):
    """Pass only registered whole-row recovery and its compatibility proof."""
    return {**({'resume_from':cell.resume_from} if cell.resume_from is not None else {}),
            **({'checkpoint_compatibility':cell.checkpoint_compatibility}
               if cell.checkpoint_compatibility is not None else {})}


def run(repo,data,name,out, runtime_config=None):
    from speech_aware_evidence_acquisition.contracts import assert_execution_environment
    from speech_aware_evidence_acquisition.core.atomic_file import publish_new
    from speech_aware_evidence_acquisition.core.bundle.git_commit import require_clean_study_repo
    from speech_aware_evidence_acquisition.core.flight.campaign import load_campaign_cells,declared_readiness,run_campaign
    from speech_aware_evidence_acquisition.core.flight.cli import assert_prepared_artifacts_current
    from speech_aware_evidence_acquisition.core.flight.factory import build_flight_runtime
    assert_execution_environment()
    commit=require_clean_study_repo(repo)
    if out.exists() or not out.resolve().is_relative_to((data/'work/codex').resolve()):raise ValueError('fresh owned output required; inspect existing attempts before resume')
    from speech_aware_evidence_acquisition.core.experiment_assets import resolve_asset
    spec=json.loads(resolve_asset(repo, f'docs/readiness/{name}/candidate.json').read_bytes())
    from registered_workload import validate_workload, assert_execution_binding
    from speech_aware_evidence_acquisition.core.flight.factory import load_external_runtime_config
    overlay = load_external_runtime_config(runtime_config) if runtime_config is not None else None
    rows=validate_workload(repo,data,name,spec,**({'runtime_overlay':overlay} if overlay else {}))
    assert_execution_binding(spec, repo=repo)
    if os.environ.get('SAEA_DEPLOYMENT_PROFILE')!=spec['profile']:raise ValueError('candidate topology differs')
    cells=load_campaign_cells(repo,name);cell,=cells
    if declared_readiness(cell,data).state!='ready':raise ValueError('candidate not ready')
    for rid,aid in [(spec['run_id'],spec['attempt_id']),(spec['fit_run_id'],spec['fit_attempt_id'])]:
        if (data/'attempts'/rid/(aid+'.json')).exists() or (data/'runs'/rid/aid).exists():raise ValueError('existing attempt: no blind replay')
    out.mkdir(parents=True)
    def save(name,doc):publish_new(out/name,(json.dumps(doc,indent=2)+'\n').encode())
    save('started.json',{'pid':os.getpid(),'time':time.time(),'study_commit':commit,'candidate':name,'profile':spec['profile'],'rows':rows})
    try:
        runtime=measured_stage('runtime_build',spec,build_flight_runtime,repo,data,model=cell.document['model_fragment'],dataset=cell.document['dataset_fragment'],baseline=cell.document['baseline_fragment'],experiment=name,run_id=cell.run_id,attempt_id=cell.attempt_id,runtime_root=data/'work/scratch/runtime-root',lock_path=repo.parents[1]/'docs/datasets.lock.json',runtime_config_path=runtime_config, **recovery_options(cell))
        measured_stage('prepared_artifact_verification',spec,assert_prepared_artifacts_current,[runtime])
        started=time.monotonic()
        def released(flight):
            save('generation-released.json', generation_release_document(
                flight, candidate=name, spec=spec, commit=commit, rows=rows,
                elapsed=time.monotonic()-started))
        result=measured_stage('campaign',spec,run_campaign,[runtime],cells=cells,repo_root=repo,data_root=data,owner='Codex-real500',expected_session_id=spec['service_session'],on_generation_released=released)
        save('campaign.json',result)
        assert_campaign_success(result, cell.run_id)
        save('complete.json',{'candidate':name,'rows':rows,'campaign_wall_seconds':time.monotonic()-started,'includes_preflight_preprocess_scoring':True,'profile':spec['profile'],'result':result})
        return {'candidate':name,'rows':rows,'completed':True}
    except BaseException as error:
        save('failed.json',{'type':type(error).__name__,'error':str(error),'automatic_retry':False,'preserve':'attempt costs, FIT contacts, complete-row checkpoints and unresolved requests'})
        raise


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    for key in ('repo','data','out'):p.add_argument('--'+key,type=Path,required=True)
    p.add_argument('--runtime-config',type=Path)
    p.add_argument('--candidate',required=True);a=p.parse_args()
    print(json.dumps(run(a.repo,a.data,a.candidate,a.out,a.runtime_config)))
