"""Prepare one finite actor kit from an experiment and private site bindings."""
import argparse
import errno
import hashlib
import json
import math
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from finite_groups import identity
from package_flow import Flow, encode, put, read
from reward_kernel import check
from stage_finite_actor import check_capacity, copy_verified, fsync_dir, sha

HERE = Path(__file__).resolve().parent
LAUNCH = HERE.parent / 'rl-ready-window-configuration'


def prepared_kit(dst, snapshot, provenance, generation, scoring_role, kit_role):
    """Recognize an already committed kit without copying its payload again."""
    stage = dst/'STAGE.json'
    required = [stage, dst/'PROVENANCE.json', dst/'RESOLVED.json']
    check(all(p == p.resolve() and p.is_file() for p in required),
          'existing kit has no complete preparation receipt')
    receipt = read(required[1])
    raw = stage.read_bytes()
    current = json.loads(raw)
    check(receipt == dict(provenance, stage_sha256=hashlib.sha256(raw).hexdigest(), kit_role=kit_role)
          and read(required[2]) == snapshot
          and current['documents']['generation'][1] == hashlib.sha256(encode(generation)).hexdigest()
          and ('anchor_score_only' in current) == scoring_role,
          'existing kit belongs to a different experiment, generation or stage')
    return stage

def experiment_training_image(experiment):
    """All direct PG FSDP roles use the same immutable Docker image."""
    if experiment.get('producer_plan', {}).get('supply') != 'teacher_forced':
        return None
    image = experiment.get('training_image')
    check(isinstance(image, str) and re.fullmatch(r'sha256:[0-9a-f]{64}', image) is not None,
          'direct PG requires one pinned experiment training image ID')
    check(experiment.get('runtime_image', image) == image,
          'training and serving must use the same immutable runtime image')
    return image


def check_rollout_lora_arithmetic(plan, arithmetic, read):
    """Check the serving workers against the shared actor arithmetic once per registration."""
    if arithmetic is None:
        return
    check(isinstance(arithmetic, dict) and set(arithmetic) == {'geometry', 'source_sha256'}
          and isinstance(arithmetic['geometry'], dict) and 'source_sha256' not in arithmetic['geometry']
          and isinstance(arithmetic['source_sha256'], str)
          and re.fullmatch(r'[0-9a-f]{64}', arithmetic['source_sha256']),
          'invalid shared LoRA arithmetic')
    expected = dict(arithmetic['geometry'], source_sha256=arithmetic['source_sha256'])
    verified = set()
    for session in plan['capture_sessions'].values():
        endpoint = read(session['endpoint_ref'])
        for lane in session['lanes']:
            precision = read(read(endpoint['lanes'][lane])['precision_ref'])
            workers = precision['workers']
            check(precision.get('actual_device_execution') is True and len(workers) == 4
                  and {worker['rank'] for worker in workers} == set(range(4))
                  and all(worker.get('lora_row_geometry') == expected for worker in workers),
                  'serving LoRA arithmetic differs from the experiment: ' + lane)
            verified.add(lane)
    check(verified, 'shared LoRA arithmetic requires measured serving lanes')


def check_pg_experiment_bindings(experiment, *, check_lifetimes=False):
    """Check that the registered score tables can actually reach the consumer."""
    from package_roles import pinned
    plan = experiment['producer_plan']
    roles = experiment['roles']
    producer, archive = roles['producer'], roles['archive']
    scorer, consumer = experiment['anchor_scorer'], experiment['consumer']
    producer_boot = experiment['capture_placement']['producer_boot']
    check(producer.get('boot_id') == producer_boot and archive.get('boot_id')
          and archive['boot_id'] != producer_boot,
          'direct PG requires the producer boot and a distinct archive boot')
    for bindings in (producer, archive):
        check(bindings.get('role_id') == plan['publisher'] and bindings.get('fence') == plan['fence'],
              'direct PG role publisher or fence differs from the producer plan')
    check(('closed_pull' in archive) != ('readonly_closed_source' in archive),
          'direct PG archive must select one sealed-source transport')
    if 'closed_pull' in archive:
        check(archive['closed_pull'].get('source_root') == producer.get('hot'),
              'direct PG archive pull points to a different producer hot directory')
        from package_read_access import configured_archive_reader
        configured_archive_reader(experiment)
    split = experiment.get('anchor_handoff') or None
    score_boot = scorer['deployment']['boot_id']
    if split is not None:
        from pg_anchor_handoff import validate_layout
        validate_layout(experiment, split)
    settings = pinned(plan['settings_ref'])
    packaging, consume = settings['packaging'], settings['consume']
    mode = consume.get('boundary_worker','resident')
    check(mode in ('resident','yield_for_scoring'), 'unknown policy boundary worker placement')
    if (packaging.get('generations_in_run',1)>1
            and scorer['deployment'].get('guard')==consumer['deployment'].get('guard')
            and score_boot==consumer['deployment']['boot_id']):
        check(mode=='yield_for_scoring',
              'the anchor scorer shares the resident training guard; configure consume.boundary_worker=yield_for_scoring')
    check(consumer['source'] == roles['registration_root']
          and (split is not None or (scorer['source'] == plan['output_root'] and score_boot == producer_boot))
          and scorer['deployment']['bundle'] != consumer['deployment']['bundle'],
          'direct PG scorer and consumer do not address their registered roles')
    check(archive.get('archive_root') == scorer['archive_root'] == consumer['archive_root'],
          'direct PG archive and workers disagree on the archive directory')
    score_root = Path(scorer['deployment']['bundle']) / 'hot' / 'anchor-scores'
    check(split is not None or producer.get('teacher_forced_score_root') == str(score_root),
          'direct PG producer is configured to read a different anchor score directory')
    if check_lifetimes:
        now = time.time()
        for name, kit in (('anchor scorer', scorer), ('consumer', consumer)):
            owner = kit.get('owner')
            if owner == 'resident':
                owner = kit['deployment'].get('owner')
            check(isinstance(owner, dict), f'{name} requires a configured worker lifetime')
            check_lifetime(name, owner, 'max_idle_seconds', now)
        for name, binding in (('producer', producer), ('archive', archive)):
            check_lifetime(name, binding, 'idle_seconds', now)


def check_lifetime(name, owner, idle_key, now):
    deadline, poll, idle = (owner.get(k) for k in ('deadline_epoch', 'poll_seconds', idle_key))
    check(all(type(value) in (int, float) and math.isfinite(value) for value in (deadline, poll, idle))
          and deadline > now and 0 < poll <= idle,
          f'{name} requires an unexpired deadline and 0 < poll_seconds <= {idle_key}')


def prepare(experiment, site, role='consumer', *, anchor_retry=None):
    from multimodal_jev.local_config import load_config
    from package_roles import pinned
    cfg, provenance = load_config(experiment, site)
    experiment_snapshot=cfg
    training_image=experiment_training_image(experiment_snapshot)
    if training_image is not None:
        check_pg_experiment_bindings(experiment_snapshot)
    producer=None
    scoring_role=role in ('anchor_scorer','boundary_candidate_scorer')
    check((role=='consumer' or scoring_role) and (not scoring_role or cfg['schema']=='finite-experiment-v1'),
          'anchor scoring needs the original finite experiment')
    if cfg['schema']=='finite-experiment-v1':
        producer=cfg['producer_plan'];cfg=dict(cfg[role])
        if anchor_retry is not None:
            check(training_image is not None and scoring_role and set(anchor_retry)==
                  {'schema','destination','bundle'}
                  and anchor_retry['schema']=='finite-anchor-retry-v1'
                  and all(isinstance(anchor_retry[k],str) for k in ('destination','bundle')),
                  'invalid anchor scorer retry deployment')
            owner=Path(cfg['deployment']['bundle'])
            trainer=Path(cfg['deployment']['trainer'])
            bundle=Path(anchor_retry['bundle'])
            destination=Path(anchor_retry['destination'])
            check(bundle.is_absolute() and bundle==bundle.resolve()
                  and bundle.parent==owner.parent==trainer.parent
                  and bundle not in (owner,trainer,Path(experiment_snapshot['consumer']['deployment']['bundle']))
                  and re.fullmatch(r"[a-z0-9][a-z0-9.-]+", bundle.name)
                  and destination.is_absolute() and destination==destination.resolve()
                  and all(not (destination.is_relative_to(other) or other.is_relative_to(destination))
                          for other in (bundle,owner,trainer,Path(cfg['destination']))),
                  'anchor retry must use a distinct sibling worker bundle and a separate kit')
            cfg['deployment']=dict(cfg['deployment'],retry_anchor_owner=str(owner),bundle=str(bundle))
            cfg['destination']=str(destination)
            # This is a new deployment of the same scoring role. The original
            # macro resolution and producer registration must remain unchanged.
            kit_role=dict(role=role,retry=anchor_retry)
        else:
            kit_role=role
        handoff=experiment_snapshot.get('anchor_handoff') or None
        expected_root=(experiment_snapshot['roles']['registration_root'] if role=='consumer' else
                       handoff['registration_mirror'] if handoff else producer['output_root'])
        check(cfg['source']==expected_root,'worker must use its registered generation root')
        check(('anchor_score_only' in cfg)==scoring_role, 'configuration does not select this worker role')
        if role == 'consumer' and handoff:
            # The scorer and consumer share one boot. The validated material
            # import already installed the exact registration on that host.
            # The archive's independent client has its own local mirror.
            from pg_anchor_handoff import boot
            check(boot() == cfg['deployment']['boot_id'],
                  'split consumer must prepare on its configured worker boot')
            cfg['source'] = handoff['registration_mirror']
        path=Path(cfg['source'])/'GENERATION.json'
        registration=path.with_name('REGISTERED.json')
        if role=='consumer' and not handoff and 'closed_pull' in experiment_snapshot['roles']['archive']:
            from finite_closed_pull import ensure_registration
            ensure_registration(experiment_snapshot,provenance,path.parent)
        check(path==path.resolve() and registration==registration.resolve(),
              'redirected generation registration')
        generation_bytes=path.read_bytes()
        generation=json.loads(generation_bytes)
        if role == 'consumer' and handoff:
            from pg_anchor_handoff import material_receipt
            receipt_path = path.with_name('ANCHOR-MATERIAL-READY.json')
            check(receipt_path == receipt_path.resolve() and
                  read(receipt_path) == material_receipt(Flow(generation), handoff['material_source_root']),
                  'consumer registration does not match the completed local material handoff')
        expected=dict(plan=identity(producer),generation=identity(generation),provenance=provenance)
        record=read(registration)
        check(path==path.resolve() and registration==registration.resolve() and
              all(record.get(key)==value for key,value in expected.items()) and
              set(record['capture_admissions'])==(set() if producer.get('supply')=='teacher_forced'
                                                  else set(producer['capture_sessions'])),
              'registered plan differs from the original reserved draws')
        cfg['producer_generation_sha256']=hashlib.sha256(generation_bytes).hexdigest()
    historical = cfg['schema']=='finite-historical-kit-v1'
    check(anchor_retry is None or producer is not None, 'anchor retry requires the original experiment')
    check(historical or cfg['schema']=='finite-producer-kit-v1','unsupported kit')
    src, dst = map(Path, (cfg['source'], cfg['destination']))
    check(src.is_absolute() and src == src.resolve() and src.is_dir() and
          dst.is_absolute() and dst == dst.resolve() and
          not dst.is_relative_to(src) and not src.is_relative_to(dst), 'invalid kit paths')
    if dst.exists():
        check(training_image is not None and dst.is_dir(), 'invalid or used kit destination')
        return prepared_kit(dst, experiment_snapshot, provenance, generation,
                            scoring_role, kit_role)
    if historical:
        diag = read(src/'DIAGNOSTIC.json')
        generation = diag['generation_document']
    elif producer is None:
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
              and (generation['generation']==0 or scoring_role)
              and generation['anchor']==cfg['deployment']['behavior_policy_ref']['sha256']
              and type(cfg['tail']) is bool,'expected a newly registered initial generation')
    check_capacity(dst.parent, (m['bytes'] if historical else 0) + cfg['kit_reserve_bytes'])
    temp = Path(tempfile.mkdtemp(prefix='.finite-kit-', dir=dst.parent))
    try:
        owner = cfg['owner']
        if experiment_snapshot['schema'] == 'finite-experiment-v1' and owner == 'resident':
            owner = cfg['deployment'].get('owner')
        check(isinstance(owner, dict) and {'deadline_epoch','max_idle_seconds','poll_seconds','max_commands'} <= set(owner),
              'resident lifetime requires a configured owner mapping')
        stage = dict(cfg['deployment'], run=generation['run'], phase=cfg['phase'], owner=owner)
        if training_image is not None:
            stage['training_image'] = training_image
        arithmetic = experiment_snapshot.get('lora_arithmetic')
        if arithmetic is not None:
            check(training_image is not None and generation.get('lora_arithmetic') == arithmetic,
                  'worker LoRA arithmetic differs from generation registration')
            stage['lora_arithmetic'] = arithmetic
        else:
            check('lora_arithmetic' not in generation, 'worker omitted registered LoRA arithmetic')
        if role=='consumer' and producer and 'closed_pull' in experiment_snapshot['roles']['archive']:
            archive = experiment_snapshot['roles']['archive']
            if 'reader_uid' in archive or 'reader_uid' in stage:
                from package_read_access import configured_archive_reader
                configured_archive_reader(experiment_snapshot)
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
        scoring=cfg.get('anchor_score_only')
        if scoring is not None:
            producer_role=experiment_snapshot['roles']['producer']
            check(producer is not None and not historical and generation.get('supply')=='teacher_forced'
                  and set(scoring)==({'material_root','candidate_policy_ref'}
                                      if role=='boundary_candidate_scorer' else {'material_root'})
                  and 'recovery' not in stage
                  and (handoff or role=='boundary_candidate_scorer' or
                       Path(producer_role['teacher_forced_score_root'])==Path(stage['bundle'])/'hot/anchor-scores'),
                  'the read-only anchor role requires a newly registered direct PG generation')
            source_bindings=registration.with_name('SOURCE-BINDINGS.json')
            refs=dict(bindings=dict(path=str(source_bindings),sha256=sha(source_bindings),bytes=source_bindings.stat().st_size),
                      scorer=producer['anchor_scorer_ref'])
            for name_key,ref in refs.items():
                name='ANCHOR-'+name_key.upper()+'.json'
                copy(Path(ref['path']),name,ref['sha256'],ref['bytes'])
            check(identity(pinned(refs['bindings']))==generation['source_digest'], 'anchor scoring source changed')
            stage['anchor_score_only']=dict(material_root=scoring['material_root'],
                documents={r:['ANCHOR-'+r.upper()+'.json',x['sha256']] for r,x in refs.items()})
            if handoff:
                from pg_anchor_handoff import verify_local_material
                check(scoring['material_root']==experiment_snapshot['anchor_scorer']['anchor_score_only']['material_root']
                      and stage['boot_id']==experiment_snapshot['anchor_scorer']['deployment']['boot_id'],
                      'candidate scorer must use the same admitted material replica')
                verify_local_material(handoff, flow, pinned(refs['bindings']))
                stage['anchor_score_only']['material_source_root']=handoff['material_source_root']
                stage['anchor_score_only']['scoring_boot']=stage['boot_id']
            policy_ref = scoring.get('candidate_policy_ref')
            if policy_ref is None and generation['generation']>0:
                policy_ref = stage['behavior_policy_ref']
            if policy_ref is not None:
                from pg_scoring_policy import fitted_assets
                policy = pinned(policy_ref)
                publication_ref, manifest_ref = policy['publication_ref'], policy['asset_manifest_ref']
                profile = pinned(producer['profile_ref'])
                assets = fitted_assets(policy, pinned(publication_ref), pinned(manifest_ref),
                                       model=profile['model_inputs']['serving_model'])
                stage['anchor_score_only']['fitted_policy'] = {'weights': assets}
                for key, ref in (('policy',policy_ref),('publication',publication_ref),('manifest',manifest_ref)):
                    name = 'SCORING-'+key.upper()+'.json'
                    copy(Path(ref['path']),name,ref['sha256'],ref['bytes'])
                    stage['anchor_score_only']['fitted_policy'][key] = [name,ref['sha256']]
                for name, ref in assets.items():
                    copy(Path(ref['path']),'scoring-adapter/'+name,ref['sha256'],ref['bytes'])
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
        for name_key,data in docs.items():
            name=name_key.upper()+'.json'
            put(temp/name,data)
            stage['documents'][name_key]=[name,sha(temp/name)]
        from finite_resident import MEMBERS
        sources={name:HERE/name for name in (*MEMBERS,'finite_owner.py','finite_launch.py','finite_decision.py','policy_bounds.py')}
        if 'sampling_curriculum' in docs['settings']['packaging']:
            sources['curriculum.py'] = HERE/'curriculum.py'
        sources['events.py']=LAUNCH/'source/events.py'
        sources['continuous_policy.py']=LAUNCH/'source/continuous_policy.py'
        if arithmetic is not None:
            source = LAUNCH/'source/lora_row_precision.py'
            check(sha(source) == arithmetic['source_sha256'], 'qualified LoRA arithmetic source differs')
            sources['lora_row_precision.py'] = source
        if scoring is not None:
            sources.update({name:HERE/name for name in ('pg_anchor_scores.py','pg_scoring_policy.py','pg_producer.py','train_sources.py','stage_finite_actor.py')})
            sources['reference_batch.py']=LAUNCH/'source/reference_batch.py'
        if cfg['schema']=='finite-producer-kit-v1' and generation.get('queue_retention'):
            sources['pull_closed.py']=LAUNCH/'source/pull_closed.py'
        sources.update({name:LAUNCH/name for name in ('retained_hf_fsdp_control.py','launch_retained_hf_fsdp.py')})
        stage['overlay']={name:copy(p,name) for name,p in sources.items()}
        if scoring is None:
            copy(HERE/'stage_finite_actor.py','stage_finite_actor.py')
        put(temp/'STAGE.json',stage)
        put(temp/'EXPERIMENT.json',read(Path(experiment)))
        put(temp/'RESOLVED.json',experiment_snapshot)
        put(temp/'PROVENANCE.json',dict(provenance,stage_sha256=sha(temp/'STAGE.json'),
                                        kit_role=kit_role if producer is not None else role))
        fsync_dir(temp)
        try:
            os.rename(temp,dst)
        except OSError as error:
            if training_image is None or error.errno not in (errno.EEXIST, errno.ENOTEMPTY):
                raise
            return prepared_kit(dst, experiment_snapshot, provenance, generation,
                                scoring_role, kit_role)
        fsync_dir(dst.parent)
    finally:
        if temp.exists(): shutil.rmtree(temp)
    return dst/'STAGE.json'


if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--experiment',type=Path,required=True)
    p.add_argument('--site',type=Path,required=True)
    p.add_argument('--role',choices=('consumer','anchor_scorer','boundary_candidate_scorer'),default='consumer')
    p.add_argument('--anchor-retry',type=Path,help='private retry deployment; preserves the original registration')
    a=p.parse_args()
    print(prepare(a.experiment,a.site,a.role,anchor_retry=read(a.anchor_retry) if a.anchor_retry else None))
