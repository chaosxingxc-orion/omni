"""Prepare one finite actor kit from an experiment and private site bindings."""
import argparse
import os
import shutil
import tempfile
from pathlib import Path

from finite_groups import identity
from package_flow import Flow, put, read
from reward_kernel import check
from stage_finite_actor import check_capacity, copy_verified, fsync_dir, sha

HERE = Path(__file__).resolve().parent
LAUNCH = HERE.parent / 'rl-ready-window-configuration'


def prepare(experiment, site):
    from multimodal_jev.local_config import load_config
    from package_roles import pinned
    cfg, provenance = load_config(experiment, site)
    experiment_snapshot=cfg
    producer=None
    if cfg['schema']=='finite-experiment-v1':
        producer=cfg['producer_plan'];cfg=dict(cfg['consumer'])
        check(cfg['source']==experiment_snapshot['roles']['registration_root'],
              'consumer and archive must use the same registration binding')
        path=Path(cfg['source'])/'GENERATION.json'
        registration=path.with_name('REGISTERED.json')
        if 'closed_pull' in experiment_snapshot['roles']['archive']:
            from finite_closed_pull import ensure_registration
            ensure_registration(experiment_snapshot,provenance,path.parent)
        expected=dict(plan=identity(producer),generation=identity(read(path)),provenance=provenance)
        record=read(registration)
        check(path==path.resolve() and registration==registration.resolve() and
              all(record.get(key)==value for key,value in expected.items()) and
              set(record['capture_admissions'])==set(producer['capture_sessions']),
              'registered plan differs from the original reserved draws')
        cfg['producer_generation_sha256']=sha(path)
    historical = cfg['schema']=='finite-historical-kit-v1'
    check(historical or cfg['schema']=='finite-producer-kit-v1','unsupported kit')
    src, dst = map(Path, (cfg['source'], cfg['destination']))
    check(src.is_absolute() and src == src.resolve() and src.is_dir() and
          dst.is_absolute() and dst == dst.resolve() and not dst.exists() and
          not dst.is_relative_to(src) and not src.is_relative_to(dst), 'invalid kit paths')
    if historical:
        diag = read(src/'DIAGNOSTIC.json')
        generation = diag['generation_document']
    else:
        p=src/'GENERATION.json'
        check(p==p.resolve() and sha(p)==cfg['producer_generation_sha256'],'unregistered generation plan')
        generation=read(p)
    flow = Flow(generation)
    if historical:
        m = diag['manifest']
        flow._check_manifest(m, 0)
        check(diag['schema'] == 'historical-offline-diagnostic-v1' and flow.key == diag['generation']
              and generation['purpose'] == 'historical_offline_diagnostic' and len(generation['slots']) == 1
              and sha(src/'DIAGNOSTIC.json') == cfg['diagnostic_sha256'], 'unregistered diagnostic source')
    else:
        check(generation['purpose']=='fresh_generation' and generation.get('capture_sources') and 'source_inventory_sha256' not in generation
              and generation['generation']==0 and generation['anchor']==cfg['deployment']['behavior_policy_ref']['sha256']
              and type(cfg['tail']) is bool,'expected a newly registered initial generation')
    check_capacity(dst.parent, (m['bytes'] if historical else 0) + cfg['kit_reserve_bytes'])
    temp = Path(tempfile.mkdtemp(prefix='.finite-kit-', dir=dst.parent))
    try:
        stage = dict(cfg['deployment'], run=generation['run'], phase=cfg['phase'], owner=cfg['owner'])
        def copy(p, target, digest=None, size=None):
            digest = digest or sha(p)
            copy_verified(p, temp/target, digest, size)
            return digest
        if historical:
            stage.update(purpose='historical_offline_diagnostic_only',diagnostic_sha256=cfg['diagnostic_sha256'])
            copy(src/'DIAGNOSTIC.json', 'DIAGNOSTIC.json', stage['diagnostic_sha256'])
            archive = src/'local-package'
            source_seal = flow.index(archive,'sealed',0)
            check(source_seal == source_seal.resolve() and read(source_seal) == m,'unsealed or wrong source')
            rel = Path('local-package/payload')/m['content']
            copy(src/rel, rel, m['content'], m['bytes'])
            put(flow.index(temp/'local-package','sealed',0),m)
        else:
            stage.update(purpose='fresh_generation',archive_root=cfg['archive_root'],tail=cfg['tail'])
        docs = ({k:pinned(producer[k+'_ref']) for k in ('objective','profile','settings')} if producer else
                {k:read((Path(experiment).resolve().parent/v).resolve()) for k,v in cfg['documents'].items()})
        check(set(docs)=={'objective','profile','settings'} and identity([docs['objective'],docs['profile']]) == generation['contract'],
              'documents differ from the producer contract')
        if not historical and 'settings_digest' in generation:
            check(identity(docs['settings'])==generation['settings_digest'],'producer and consumer package settings differ')
        phase = cfg['curriculum_phase']
        check(phase['id']==stage['phase'] and set(phase['nodes'])==set(generation['nodes'])==set(phase['node_loss_weights']),
              'wrong training phase')
        docs.update(generation=generation,curriculum=dict(schema='harness-failure-curriculum-v1',phases=[phase]))
        from stream_cursor import StreamCursor
        StreamCursor(flow,docs['settings'],tail=True if historical else cfg['tail'])
        stage['documents']={}
        for role,data in docs.items():
            name=role.upper()+'.json'
            put(temp/name,data)
            stage['documents'][role]=[name,sha(temp/name)]
        from finite_resident import MEMBERS
        sources={name:HERE/name for name in (*MEMBERS,'finite_owner.py','finite_launch.py','finite_decision.py','policy_bounds.py')}
        sources['events.py']=LAUNCH/'source/events.py'
        sources['continuous_policy.py']=LAUNCH/'source/continuous_policy.py'
        if cfg['schema']=='finite-producer-kit-v1' and generation.get('queue_retention'):
            sources['pull_closed.py']=LAUNCH/'source/pull_closed.py'
        sources.update({name:LAUNCH/name for name in ('retained_hf_fsdp_control.py','launch_retained_hf_fsdp.py')})
        stage['overlay']={name:copy(p,name) for name,p in sources.items()}
        copy(HERE/'stage_finite_actor.py','stage_finite_actor.py')
        put(temp/'STAGE.json',stage)
        put(temp/'EXPERIMENT.json',read(Path(experiment)))
        put(temp/'RESOLVED.json',experiment_snapshot)
        put(temp/'PROVENANCE.json',dict(provenance,stage_sha256=sha(temp/'STAGE.json')))
        fsync_dir(temp)
        os.rename(temp,dst)
        fsync_dir(dst.parent)
    finally:
        if temp.exists(): shutil.rmtree(temp)
    return dst/'STAGE.json'


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment',type=Path,required=True)
    p.add_argument('--site',type=Path,required=True)
    a=p.parse_args()
    print(prepare(a.experiment,a.site))
