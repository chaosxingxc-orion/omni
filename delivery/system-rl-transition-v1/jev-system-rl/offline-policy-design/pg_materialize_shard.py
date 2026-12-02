"""Build one task TRAIN shard on the native Omni harness, without model generation."""
import argparse
from contextlib import contextmanager
from pathlib import Path

from compile_fresh_generation import release_ref
from finite_groups import identity
from package_flow import mkdir, put
from package_inputs import configured_processor
from package_roles import pinned, require_local
from pg_native_material import Material, official_train_annotation, seal_material, verified_route, verified_selection
from reward_kernel import check
from train_sources import SCOPES, source_document


ROUTE_FILES = {'S2': 'NATIVE-ROUTE-S1.json', 'D': 'NATIVE-ROUTE-PS2.json',
               'system': 'NATIVE-ROUTE-PS2.json'}


def capture_route_lookup(scope, windows, roots, *, read, pin, registration_root=None, candidate_settings=None):
    """Index registered draw locations once. Resolve only the current row's sealed prefixes."""
    check(scope in ROUTE_FILES and isinstance(windows, list) and windows,
          'registered native route windows require an upstream task')
    roots = [Path(root) for root in roots]
    check(roots and all(root.is_absolute() and root == root.resolve() for root in roots),
          'invalid native route journal roots')
    locations = {}
    seen = set()
    for prepared_ref in windows:
        window = read(prepared_ref)
        selected = Path(window['selected']['path'])
        root = selected.parent
        check(selected == root / 'SELECTED.json' and selected.is_absolute() and selected == selected.resolve()
              and root not in seen and any(root.is_relative_to(base) for base in roots)
              and prepared_ref['path'] == str(root.parent / 'PREPARED.json')
              and window['input']['path'] == str(root / 'INPUT.json')
              and root / 'INPUT.json' == (root / 'INPUT.json').resolve(),
              'native capture window outside configured journal roots or registered twice')
        seen.add(root)
        captured = read(window['input'])
        check(captured['output_root'] == str(root) and captured['capture'].get('native_route_evidence') is True
              and captured.get('rollout_scope', captured['sampling']['scope']) == 'system',
              'native route window is not an evidence-producing system capture')
        if scope in ('D','system') and candidate_settings is not None:
            check(captured['capture'].get('native_d_profile_ref', {}).get('sha256') ==
                  candidate_settings['d_prompt_profile_ref']['sha256']
                  and captured['prompt_context_limit']==candidate_settings['context_limit']
                  and captured['capture']['completion_tokens_by_node']==candidate_settings['completion_tokens_by_node'],
                  'recorded D output contract or horizons differ from the training configuration')
        finite = captured.get('finite_capture')
        check(not captured['capture'].get('native_boundary_scope')
              and (not finite or (finite.get('admission') != 'native_boundary'
                   and (finite.get('admission') == 'native_route_evidence'
                        or finite['registration_root'] != registration_root))),
              'TRAIN route evidence cannot come from an adoption panel or depend on its own registration')
        selected_doc = read(window['selected'])
        learning = read(captured['learning_config_ref'])
        replicates = learning['kernel']['G']
        check(type(replicates) is int and replicates > 0 and selected_doc['version']
              and selected_doc['schema'] == 'selected-fresh-cohort-v1'
              and selected_doc['synthetic_fixture'] is False
              and selected_doc['policy'] == captured['policy']
              and selected_doc['group_ids'] == [d['group_id'] for d in selected_doc['draws']],
              'invalid native capture window geometry')
        indexes = set()
        for draw in selected_doc['draws']:
            row = draw['record']
            index = draw['draw_index']
            check(type(index) is int and index >= 0 and index not in indexes
                  and row['split'] == 'TRAIN' and row['synthetic_fixture'] is False
                  and row['sample_id'] and row['recording_ref_id'] and draw['group_id'],
                  'duplicate or invalid native capture draw')
            indexes.add(index)
            loc = (root / 'groups' / str(index), selected_doc['version'], draw)
            locations.setdefault((row['sample_id'], row['recording_ref_id']), []).append((loc, replicates))

    def lookup(sample):
        refs = []
        for (group, version, draw), replicates in locations.get((sample['sample_id'], sample['reference_id']), ()):
            for replicate in range(replicates):
                episode = group / ('episode-' + str(replicate))
                path = episode / ROUTE_FILES[scope]
                if not path.exists():
                    continue
                check(path == path.resolve() and path.is_file(), 'redirected native capture prefix')
                ref = pin(path)
                witness = read(ref)
                draw_ref = witness['selected_draw_ref']
                journal_ref = witness['original_journal_ref']
                check(draw_ref['path'] == str(episode / 'NATIVE-ROUTE-DRAW.json')
                      and journal_ref['path'] == str(episode / 'NATIVE-ROUTE-JOURNAL.json')
                      and read(draw_ref) == draw and read(journal_ref)['journal_run_id'] == version,
                      'native capture prefix does not belong to the registered draw')
                refs.append(ref)
        return refs

    return lookup


def upstream_activations(scope, spec, read):
    """Resolve the registered adapter identity per parent node and serving lane."""
    need={'S2':{'S1'},'D':{'P','S1','S2'},'system':{'P','S1','S2'}}.get(scope,set())
    if not need:
        return {}
    check(spec.get('schema')=='omni-native-pg-upstream-v1' and need<=set(spec['nodes']),
          'missing explicit native parent policy vector')
    result={}
    for node in sorted(need):
        binding=spec['nodes'][node]; policy=read(binding['policy_ref']); ep=read(binding['endpoint_ref'])
        weights,=[a for a in policy['assets'] if Path(a['path']).name=='adapter_model.safetensors']
        check(ep['schema']=='continuous-training-endpoints-v1' and ep['fixture'] is False and ep['passed'] is True
              and ep['policy_version']==policy['version'] and ep['asset_manifest_ref']==policy['asset_manifest_ref']
              and ep['model']==policy['model'] and ep['thinking'] is policy['thinking'] is False,
              'upstream endpoint is not the registered LoRA policy')
        allowed=[]
        for lane in binding['lanes']:
            member=read(ep['lanes'][lane]); ref=member['activation_ref']; running=read(ref)
            check(member['lane']==lane and running['fixture'] is False and running['base'] is False
                  and running['policy_version']==policy['version'] and running['weights_ref']['sha256']==weights['sha256']
                  and running['source_boot']==running['service_identity']['source_boot']
                  and type(running['adapter_id']) is int and running['adapter_id']>0,
                  'upstream lane does not attest the configured adapter')
            allowed.append(dict(activation_sha256=ref['sha256'],adapter_id=running['adapter_id'],
                                policy_version=policy['version'],adapter_sha256=weights['sha256']))
        check(allowed and len({r['activation_sha256'] for r in allowed})==len(allowed),
              'missing or duplicate upstream activation')
        result[node]=allowed
    return result


def build(cfg, root, *, read=pinned, pin=release_ref):
    """The manifest is an ordered roster from one versioned official TRAIN scope."""
    from official import sources
    with sources(dict(capture=dict(official_source_config_ref=cfg['official_source_config_ref']))) as (bound,_):
        return build_bound(cfg,root,bound,read=read,pin=pin)


def seal_shared_dataset(cfg, root, *, read=pinned, pin=release_ref):
    """Seal the ordered official population once; no per-node selections or outcomes."""
    import hashlib
    import json
    from official import sources

    root = Path(root)
    require_local(root, cfg['storage_budget_bytes'])
    size = cfg['rows_per_shard']
    check(type(size) is int and size > 0, 'invalid shared TRAIN shard size')
    business = cfg['business_ref']
    check(not read(business).get('synthetic'), 'fixture business source')
    rows, shards, seen, ids = [], [], set(), set()

    def flush():
        shard = dict(schema='omni-shared-train-shard-v1', split='TRAIN', rows=rows)
        path = root/'shared-shards'/(identity(shard)+'.json')
        put(path, shard)
        shards.append(dict(ref=pin(path), count=len(rows)))
        rows.clear()

    with sources(dict(capture=dict(official_source_config_ref=cfg['official_source_config_ref']))) as (bound,_):
        for domain, spec in sorted(bound.domains.items()):
            index = spec['index_ref']
            digest = hashlib.sha256()
            count = 0
            with Path(index['path']).open('rb') as stream:
                for line in stream:
                    digest.update(line)
                    rec = json.loads(line)
                    rid = rec['reference_id']
                    sid = 'slurp:train:'+str(rec['utterance_id']).zfill(6)+':'+Path(rec['recording_file']).stem
                    check(rec['domain']==domain and rid and rid not in seen and sid not in ids,
                          'duplicate or foreign official TRAIN recording')
                    seen.add(rid)
                    ids.add(sid)
                    count += 1
                    rows.append(dict(split='TRAIN',sample_id=sid,**{k:rec[k] for k in
                                     ('domain','reference_id','source_id','source_record_sha256','recording_file')}))
                    if len(rows)==size:
                        flush()
            check(digest.hexdigest()==index['sha256'] and count==spec['spec']['recording_refs'],
                  'shared TRAIN inventory changed or incomplete')
    if rows:
        flush()
    doc = dict(schema='omni-shared-official-train-v1',split='TRAIN',shards=shards,
               recordings=len(seen),business_ref=business,official_source_config_ref=cfg['official_source_config_ref'])
    path=root/'shared-datasets'/(identity(doc)+'.json')
    put(path,doc)
    return pin(path)


def seal_source(cfg, root, *, read=pinned, pin=release_ref):
    """Publish each task's inputs for the original controller to reserve by cursor."""
    check(cfg['schema']=='omni-native-pg-source-job-v1', 'invalid task TRAIN source job')
    root=Path(root)
    require_local(root,cfg['storage_budget_bytes'])
    source=source_document(cfg['scope'],cfg['version'],cfg['shard_refs'],read)
    path=root/'task-train-source'/(identity(source)+'.json')
    put(path,source)
    return dict(count=source['recordings'],ref=pin(path))


def seal_roster(cfg, root, *, read=pinned, pin=release_ref):
    """Publish source cursors over stable TRAIN identities and harness inputs."""
    root=Path(root)
    require_local(root,cfg['storage_budget_bytes'])
    scope=cfg['scope']
    inputs=read(cfg['source_ref'])
    check(cfg['schema']=='omni-native-pg-roster-job-v1' and scope in SCOPES
          and inputs['schema']=='omni-official-train-task-input-v1'
          and inputs['split']=='TRAIN' and inputs['scope']==scope and inputs['version'] and inputs['rows'],
          'invalid stable task TRAIN roster')
    return seal_roster_rows(scope, inputs['version'], inputs['rows'], root, read=read, pin=pin)


def seal_roster_rows(scope, version, inputs, root, *, read, pin):
    rows=[]
    seen=set()
    for row in inputs:
        check(set(row)=={'sample_ref','business_ref'}, 'keep generation evidence out of stable TRAIN rosters')
        sample=read(row['sample_ref'])
        sid=sample['sample_id']
        check(sample['split']=='TRAIN' and sid and sid not in seen, 'duplicate or foreign TRAIN recording')
        seen.add(sid)
        raw=dict(row,schema='omni-native-task-recording-v1',scope=scope,recording=sid)
        path=root/'recordings'/(identity(raw)+'.json')
        put(path,raw)
        rows.append(dict(split='TRAIN',scope=scope,recording=sid,input_ref=pin(path)))
    shard=dict(schema='omni-task-train-shard-v1',scope=scope,split='TRAIN',version=version,rows=rows)
    path=root/'shards'/(identity(shard)+'.json')
    put(path,shard)
    return dict(count=len(rows),ref=pin(path))


def seal_capture_rosters(cfg, root, *, read=pinned, pin=release_ref):
    """Import each task's declared recordings from its closed TRAIN windows."""
    from official import sources

    root = Path(root)
    require_local(root, cfg['storage_budget_bytes'])
    tasks = cfg.get('tasks')
    check(isinstance(tasks, dict) and tasks and set(tasks) <= set(SCOPES)
          and not {'scopes', 'version', 'windows'}.intersection(cfg),
          'configure an explicit TRAIN capture selection and windows for each task')

    windows = {}
    def capture_rows(refs):
        check(isinstance(refs, list) and refs, 'explicit TRAIN capture closures required')
        for window in refs:
            prepared_ref = window['prepared_ref']
            cohort = Path(prepared_ref['path']).parent / 'cohort'
            closed_ref = window['closed_ref']
            key = identity([prepared_ref, closed_ref])
            if key in windows:
                yield from windows[key]
                continue
            prepared = read(prepared_ref)
            closed = read(closed_ref)
            selection = read(prepared['selected'])
            captured = read(prepared['input'])
            check(closed_ref['path'] == str(cohort / 'GENERATION-CLOSED.json')
                  and prepared['input']['path'] == str(cohort / 'INPUT.json')
                  and prepared['selected']['path'] == str(cohort / 'SELECTED.json')
                  and closed['selected_cohort_ref'] == prepared['selected']
                  and selection['schema'] == 'selected-fresh-cohort-v1'
                  and selection['synthetic_fixture'] is False
                  and captured['capture'].get('native_route_evidence') is True
                  and not captured['capture'].get('native_boundary_scope')
                  and (captured.get('finite_capture') or {}).get('admission') != 'native_boundary'
                  and closed['groups'] == selection['group_ids'] == [d['group_id'] for d in selection['draws']],
                  'invalid or mismatched TRAIN capture closure')
            business = captured['capture']['business_config_ref']
            check(not read(business).get('synthetic'), 'fixture cannot supply a TRAIN roster')
            captures = []
            for draw in selection['draws']:
                recording = draw['record']
                sid, rid = recording['sample_id'], recording['recording_ref_id']
                check(recording['split'] == 'TRAIN' and recording['synthetic_fixture'] is False and sid and rid,
                      'non-TRAIN recording in capture roster')
                captures.append((rid, sid, business))
            windows[key] = captures
            yield from captures

    task_rows = {}
    for scope, settings in tasks.items():
        check(set(settings) == {'selection_ref', 'windows'}, 'invalid task TRAIN capture settings')
        selection = read(settings['selection_ref'])
        order = selection['recording_refs']
        version = selection['version']
        check(selection['schema'] == 'omni-native-pg-task-selection-v1'
              and selection['split'] == 'TRAIN' and selection['scope'] == scope
              and isinstance(version, str) and version and isinstance(order, list) and order
              and all(isinstance(rid, str) and rid for rid in order) and len(set(order)) == len(order),
              'invalid or duplicate task TRAIN selection')
        needed = set(order)
        matches = {}
        for rid, sid, business in capture_rows(settings['windows']):
            if rid in needed:
                row = (sid, business)
                check(matches.setdefault(rid, row) == row,
                      'conflicting source for one official task TRAIN recording')
        check(matches.keys() == needed and len({sid for sid, _ in matches.values()}) == len(needed),
              'task TRAIN selection missing from its closed windows or aliases multiple recordings')
        task_rows[scope] = (version, [(rid, *matches[rid]) for rid in order])

    result = {}
    samples = {}
    with sources(dict(capture=dict(official_source_config_ref=cfg['official_source_config_ref']))) as (source, _):
        for scope, (version, selections) in task_rows.items():
            rows = []
            for rid, sid, business in selections:
                key = (rid, sid)
                if key not in samples:
                    _, gold = source.row(rid)
                    check(gold['reference_id'] == rid, 'recording does not belong to the official TRAIN source')
                    sample = dict(split='TRAIN', sample_id=sid, **{
                        field: gold[field] for field in ('reference_id', 'source_id', 'domain',
                                                         'recording_file', 'source_record_sha256')
                    })
                    path = root / 'samples' / (identity(sample) + '.json')
                    put(path, sample)
                    samples[key] = pin(path)
                rows.append(dict(sample_ref=samples[key], business_ref=business))
            shard = seal_roster_rows(scope, version, rows, root, read=read, pin=pin)
            result[scope] = seal_source(dict(schema='omni-native-pg-source-job-v1', scope=scope,
                                            version=version, shard_refs=[shard['ref']],
                                            storage_budget_bytes=cfg['storage_budget_bytes']),
                                        root, read=read, pin=pin)
    return result


def build_bound(cfg, root, bound, *, read, pin):
    inputs=read(cfg['source_ref'])
    scope=cfg['scope']
    check(inputs['schema']=='omni-official-train-task-input-v1' and inputs['split']=='TRAIN'
          and inputs['scope']==scope and inputs['version'] and inputs['rows'], 'foreign TRAIN roster')
    with materializer(cfg,root,bound,read=read,pin=pin) as one:
        rows=[]
        seen=set()
        for row in inputs['rows']:
            sample=read(row['sample_ref'])
            sid=sample['sample_id']
            check(sid not in seen, 'duplicate TRAIN row')
            seen.add(sid)
            rows.append(dict(split='TRAIN',scope=scope,recording=sid,input_ref=one(row,sample)))
    value=dict(schema='omni-task-train-shard-v1',scope=scope,split='TRAIN',
               version=inputs['version'],rows=rows)
    path=Path(root)/'shards'/(identity(value)+'.json')
    put(path,value)
    return dict(count=len(rows),ref=pin(path))


@contextmanager
def materializer(cfg, root, bound, *, read, pin):
    """Keep the processor, sources and retrieval sessions alive across rows."""
    with native_imports():
        yield _materializer(cfg,root,bound,read=read,pin=pin)


@contextmanager
def native_imports(*, shared_train=False):
    from cohort_capture import business_scope
    from cohort_io import BASE, imports, load
    from dependencies import HERE
    # Match the formal collector's official TRAIN Session and parser imports.
    # The bare historical Session used a narrower source policy.
    with business_scope(), imports([BASE/'evaluation-dataset-release']):
        load(HERE/'asset_index.py','asset_index')
        # The search path also contains the historical executor. Bind the
        # release member explicitly, like the asset index and Session.
        import sys
        old=sys.modules.get('preparation_executor')
        try:
            if shared_train:
                load(HERE/'preparation_executor.py','preparation_executor')
            load(HERE/'business_recording.py','business')
            yield
        finally:
            if old is None:sys.modules.pop('preparation_executor',None)
            else:sys.modules['preparation_executor']=old


@contextmanager
def generation_materializers(plan, *, read=pinned, pin=release_ref):
    """Join the current generation's parent evidence to stable source rows on demand."""
    from contextlib import ExitStack
    from official import sources

    job=read(plan['task_train']['native_materializer_ref'])
    root=Path(job['output_root'])
    check(job['schema']=='omni-on-demand-pg-materializer-v1' and
          set(job['scopes'])==set(plan['nodes']), 'unregistered native materializer scopes')
    require_local(root,job['storage_budget_bytes'])
    early=read(plan['settings_ref'])['packaging'].get('first_error') if 'settings_ref' in plan else None
    if early:
        from train_first_error import select,validate
        validate(early)
        for session in plan['capture_sessions'].values():
            check(isinstance(session.get('capture_root'),str) and Path(session['capture_root']).is_absolute(),
                  'first-error session requires its native cohort capture_root')
        check('system' not in plan['nodes'] and 'shared_dataset_ref' in plan['task_train'],
              'first-error mining uses local decisions from official TRAIN')
    settings=read(job['candidate_profile_ref'])
    check(settings['completion_tokens_by_node']==plan['completion_tokens_by_node'],
          'candidate and scoring completion horizons differ')
    with ExitStack() as contexts:
        bound,_=contexts.enter_context(sources(dict(capture={
            'official_source_config_ref':job['official_source_config_ref']})))
        contexts.enter_context(native_imports(shared_train='shared_dataset_ref' in plan['task_train']))
        scorer_cache={}
        workers={}
        for scope,config in job['scopes'].items():
            allowed={'journal_read_roots','official_scorer_read_roots','route_catalog_ref','route_capture_windows'}
            check(set(config)<=allowed, 'unknown scope materializer setting')
            cfg=dict({k:v for k,v in config.items() if k not in ('route_catalog_ref','route_capture_windows')},
                     schema='omni-native-pg-shard-job-v1',scope=scope,
                     storage_budget_bytes=job['storage_budget_bytes'],processor_path=job['processor_path'],
                     candidate_profile_ref=job['candidate_profile_ref'])
            if 'shared_dataset_ref' in plan['task_train']:
                cfg['official_train_audio_roots'] = job['official_train_audio_roots']
                cfg['official_train_encoder_batch'] = job.get('official_train_encoder_batch',1)
            cfg.update({key:plan[key] for key in ('profile_ref','environment_ref','upstream_ref','native_verifier_ref')})
            if scope in ('D','system'):
                cfg.update({k:job[k] for k in ('official_scorer_assets_ref','official_scorer_workspace')})
            routes={}
            if early and scope in ('S2','D'):
                cfg.setdefault('journal_read_roots',[s['capture_root'] for s in plan['capture_sessions'].values()])
            if 'route_catalog_ref' in config:
                catalog=read(config['route_catalog_ref'])
                check(scope in ('S2','D','system') and catalog['schema']=='omni-native-route-catalog-v1'
                      and catalog['scope']==scope and catalog['split']=='TRAIN'
                      and catalog['environment']==plan['environment_ref']['sha256']
                      and catalog['upstream']==plan['upstream_ref']['sha256'] and isinstance(catalog['rows'],dict),
                      'route catalog differs from generation')
                routes=catalog['rows']
            lookup = None
            if 'route_capture_windows' in config:
                check('route_catalog_ref' not in config, 'configure one native route evidence source per scope')
                lookup = capture_route_lookup(scope, config['route_capture_windows'],
                                              cfg['journal_read_roots'], read=read, pin=pin,
                                              registration_root=plan.get('output_root'), candidate_settings=settings)
            workers[scope]=(cfg,routes,lookup)
            if scope in ('D','system'):
                official_scorer(cfg,root,scorer_cache)

        def resolve(scope,row,raw,*,cached_only=False):
            cfg,routes,lookup=workers[scope]
            if raw.get('schema') == 'omni-shared-train-row-v1':
                check(raw == dict(schema='omni-shared-train-row-v1', **row) and row['scope']==scope,
                      'shared TRAIN locator differs from cursor')
                sample=row['sample']
            else:
                check(raw['recording']==row['recording'] and raw['scope']==scope
                      and set(raw)=={'schema','recording','scope','sample_ref','business_ref'},
                      'stable TRAIN material locator differs from its cursor')
                sample=read(raw['sample_ref'])
            check(sample['sample_id']==row['recording'], 'stable TRAIN sample differs from its locator')
            selection=None
            if early:
                selection=select(plan['capture_sessions'].values(),sample,plan['policy_ref'],early,scope,read,pin)
                if selection is None or not selection['sites']:
                    if selection is None and cached_only:
                        return None
                    # An absent verdict may still arrive. Only an observed,
                    # completed recording can be excluded from a node's intake.
                    disposition='unresolved' if selection is None else 'no_signal'
                    index=dict(schema='omni-native-train-candidate-index-v1',scope=scope,split='TRAIN',
                               environment=plan['environment_ref']['sha256'],upstream=plan['upstream_ref']['sha256'],
                               recording=sample['sample_id'],source_reference=sample['reference_id'],states=[],
                               disposition=disposition,first_error_ref=selection['ref'] if selection else None)
                    path=root/'index'/(identity(index)+'.json')
                    put(path,index)
                    return pin(path)
                witness=[]
                if scope in ('S2','D'):
                    path=selection['episode']/ROUTE_FILES[scope]
                    check(path.is_file(),'closed first error lacks its native parent witness')
                    witness=[pin(path)]
            else:
                witness=lookup(sample) if lookup is not None else routes.get(row['recording'],[])
            locator = [row['input_ref'],row['row_index'],raw['business_ref']] if 'row_index' in row else row['input_ref']
            inputs=[locator,witness,{k:cfg[k]['sha256'] for k in
                    ('profile_ref','candidate_profile_ref','environment_ref','upstream_ref','native_verifier_ref')},
                    cfg.get('official_scorer_assets_ref')]
            if 'official_train_audio_roots' in cfg:
                inputs.append(cfg['official_train_audio_roots'])
            if selection:
                inputs.append(selection['ref'])
            key=identity(inputs)
            cache=root/'resolved'/scope/(key+'.json')
            if cache.is_file():
                return read(pin(cache))['index_ref']
            if cached_only and not selection:
                return None
            if scope not in materializers:
                materializers[scope]=_materializer(cfg,root,bound,read=read,pin=pin,scorer_cache=scorer_cache)
            row_input=dict(raw,native_parent_witness_refs=witness)
            if selection:
                row_input.update(first_error_sites=selection['sites'],first_error_ref=selection['ref'])
            index=materializers[scope](row_input,sample)
            if read(index)['disposition']!='unresolved':
                put(cache,dict(index_ref=index))
            return index

        materializers={}
        resolve.cached = lambda scope,row,raw: resolve(scope,row,raw,cached_only=True)
        yield resolve


def route_witness(ref, scope, sample, *, read, allowed_roots):
    """Read the native collector's compact parent snapshot, never a candidate or label."""
    path=Path(ref['path']); ep=path.parent; roots=[Path(x) for x in allowed_roots]
    names={'S2':('NATIVE-ROUTE-S1.json',{'S1'}),'D':('NATIVE-ROUTE-PS2.json',{'P','S1','S2'}),
           'system':('NATIVE-ROUTE-PS2.json',{'P','S1','S2'})}
    check(scope in names and path.is_absolute() and path==path.resolve()
          and all(p.is_absolute() and p==p.resolve() for p in roots)
          and any(ep.is_relative_to(p) for p in roots), 'native witness outside registered TRAIN journal roots')
    name,stages=names[scope]
    check(path.name==name, 'native witness does not supply this task')
    witness=read(ref)
    sid=sample['sample_id']; rid=sample['reference_id']
    prep=witness['prepared']; observed=witness['observed']
    check(witness['schema']=='omni-native-parent-witness-v1' and witness['split']==sample['split']=='TRAIN'
          and witness['sample_id']==prep['sample_id']==sid and witness['reference_id']==prep['reference_id']==rid
          and set(witness['packets'])==set(observed)==stages and witness['packets']['S1'],
          'native witness differs from the task recording')
    def member(item, name):
        p=Path(item['path']);check(p==ep/name and p==p.resolve(),'native witness redirected to a different episode')
        return item
    source=member(witness['business_ref'],'BUSINESS.json')
    journal=member(witness['original_journal_ref'],'NATIVE-ROUTE-JOURNAL.json'); original=read(journal)
    member(original['collection_config_ref'],'NATIVE-ROUTE-COLLECTION.json')
    check(original['read_roots']==[str(ep)],'native evidence reads a different episode')
    refs=witness['packets']; packets={}
    for n, ns in refs.items():
        packets[n]=[]
        for p in ns:
            pid=Path(p['path']).name.removesuffix('.packet.json')
            member(p,pid+'.packet.json');value=read(p)
            check(value['sample_id']==sid and value['request_id']==pid and value['stage']==n,
                  'native packet does not belong to this recorded decision')
            packets[n].append(value)
        check(len(packets[n])==len(observed[n]) and {p['request_id'] for p in packets[n]}==set(observed[n]),
              'native witness omits or repeats a recorded decision')
    prep=dict(prep,S1=packets['S1'])
    if 'P' in packets:
        check(len(packets['P'])==1,'native D route must bind one P decision')
        prep['P']=packets['P'][0]
    return source,journal,prep,observed,dict(
        selected_draw_ref=member(witness['selected_draw_ref'],'NATIVE-ROUTE-DRAW.json'),
        s2_packet_refs=refs.get('S2',()),resolved_s2_packets=packets.get('S2',()))


def official_scorer(cfg, root, cache):
    from dependencies import ROOT, load
    from native_d_dependencies import official_scorer_inputs

    workspace=Path(cfg['official_scorer_workspace'])
    check(workspace.is_absolute() and workspace==workspace.resolve(), 'invalid official scorer workspace')
    ref=cfg['official_scorer_assets_ref']
    read_roots=cfg['official_scorer_read_roots']
    key=identity([str(root),str(workspace),read_roots,ref])
    if key not in cache:
        # Standalone terminal scoring does not enter the materializer's import scope.
        # Load support from the active release, independent of caller PYTHONPATH.
        support=load(ROOT/'evaluation-dataset-release/eval_support.py','omni_pg_official_eval_support')
        _,pins=official_scorer_inputs(ref,workspace)
        support.io.configure_io(str(root),read_roots)
        scorer=support.OfficialScorer(source_pins=pins)
        scorer.check_distance_runtime()
        cache[key]=(scorer,support.io)
    scorer,official_io=cache[key]
    official_io.configure_io(str(root),read_roots)
    return scorer


def d_prompt_renderer(profile):
    """Apply the registered serving prompt for scoring; the D parser keeps its original packet."""
    import capture_protocol as protocol

    protocol.validate_profile(profile)
    check(protocol.output_contract_mode(profile,'D') in (protocol.SCHEMA_PROMPT, protocol.SCHEMA_USER),
          'D training requires the registered JSON prompt contract')

    def render(packet):
        check(packet['stage']=='D' and packet['wire_sha256']==identity(packet['wire']), 'unbound native D prompt')
        old=packet['wire']
        check(old.get('response_format') is not None, 'D requires the native JSON response schema')
        messages=protocol.contract_messages(old,profile,'D')
        wire=dict(old,messages=messages,chat_template_kwargs=dict(old.get('chat_template_kwargs',{}),enable_thinking=False))
        if protocol.prefix_mode(profile)==protocol.PLAIN_PREFIX:
            check(messages[-1]['role']=='user', 'native D prompt must end in the original user turn')
            messages.append(dict(role='assistant',content=''))
            wire.update(add_generation_prompt=False,continue_final_message=True)
        return dict(packet,wire=wire,wire_sha256=identity(wire))

    return render


def _materializer(cfg, root, bound, *, read, pin, scorer_cache=None):
    check(cfg['schema']=='omni-native-pg-shard-job-v1' and cfg['scope'] in SCOPES,
          'explicit task TRAIN shard required')
    root=Path(root)
    require_local(root,cfg['storage_budget_bytes'])
    scope=cfg['scope']; profile=read(cfg['profile_ref'])
    settings=read(cfg['candidate_profile_ref'])
    binding=dict(environment=cfg['environment_ref']['sha256'],upstream=cfg['upstream_ref']['sha256'],
                 verifier=cfg['native_verifier_ref']['sha256'])
    verifier=read(cfg['native_verifier_ref'])
    check(verifier['schema']=='omni-native-verifier-release-v1' and verifier['environment']==binding['environment']
          and set(verifier['code'])=={'pg_native_actions','pg_native_material','pg_materialize_shard'},
          'wrong native verifier release')
    for name,ref in verifier['code'].items():
        check(pin(Path(__file__).resolve().with_name(name+'.py'))['sha256']==ref['sha256'],
              'installed candidate verifier differs from the pinned release')
    read(cfg['environment_ref']); activations=upstream_activations(scope,read(cfg['upstream_ref']),read)
    check(settings['schema']=='omni-native-pg-candidates-v1' and set(settings['actions_by_node'])==set(SCOPES[:-1])
          and all(type(n) is int and n>=2 for n in settings['actions_by_node'].values()), 'bad candidate profile')

    from session import Session
    from transport import Unknown
    processor=Path(cfg['processor_path'])
    check(processor.is_absolute() and processor==processor.resolve() and processor.is_dir(), 'unbound processor')
    scorer=prompt=None
    if scope in ('D','system'):
        scorer=official_scorer(cfg,root,scorer_cache if scorer_cache is not None else {})
        prompt=d_prompt_renderer(read(settings['d_prompt_profile_ref']))
    prepare,positions,tokenizer=configured_processor(processor)
    sessions={}
    def session(ref, original=None):
        key=identity([ref['sha256'],original['sha256'] if original else None])
        if key not in sessions:
            doc=read(ref)
            check(not doc.get('synthetic'),'fixture business source cannot train')
            run_root=root/'harness'/key/'run'
            mkdir(run_root)
            reuse=doc['index_reuse']
            if 'schema' not in reuse:
                reuse=read(reuse)
            doc=dict(doc,index_reuse=dict(reuse,root=str(root/'index-reuse')))
            if original is None and 'official_train_audio_roots' in cfg:
                doc=dict(doc,encoder=dict(doc['encoder'],official_train_audio_roots=cfg['official_train_audio_roots'],
                                          official_train_encoder_batch=cfg['official_train_encoder_batch']))
            # Archive descriptors may name a writer's original cache. Reuse
            # only its immutable inputs, with mutable indexes in this hot root.
            local=run_root/'BUSINESS.json'
            put(local,doc)
            owner=Session(local,run_root,'replay',
                          authorization={'embedding_calls':False},execution={'enabled':False})
            sessions[key]=owner
        return sessions[key]

    def one(row,sample):
        annotation=official_train_annotation(bound,sample)
        sid=sample['sample_id']
        mat=Material(prepare=prepare,positions=positions,tokenizer=tokenizer,
                     horizons=settings['completion_tokens_by_node'],accepted_stop_ids=profile['panel']['accepted_stop_ids'],
                     eos=settings['constructed_eos_token_id'],context_limit=settings['context_limit'],
                     feature_bins=profile['model_inputs']['feature_bins'],decision_prompt=prompt)
        try:
            owner=session(row['business_ref'])
            routes=[];origins=set()
            cases=[]
            for ref in row.get('route_refs',()):
                route=read(ref)
                check(route['schema']=='omni-recorded-native-parents-v1' and route['scope']==scope
                      and route['environment']==binding['environment'] and route['upstream']==binding['upstream'],
                      'recorded upstream applicability changed')
                cases.append((route['business_ref'],route['original_journal_ref'],read(route['prepared_ref']),
                              read(route['observed_ref']),route))
            for ref in row.get('native_parent_witness_refs',()):
                cases.append(route_witness(ref,scope,sample,read=read,allowed_roots=cfg['journal_read_roots']))
            for source,journal,prep,observed,route in cases:
                namespace=identity([source['sha256'],journal['sha256']])
                check(namespace not in origins,'multiple paths share one source closure namespace')
                origins.add(namespace)
                native=session(source,journal)
                check(native.spec['retrieval_manifest']['sha256']==owner.spec['retrieval_manifest']['sha256'],
                      'recorded parent uses a different retrieval manifest')
                original=read(journal)
                local=bind_recorded(native,sample,prep,scope,original,route,read=read,pin=pin,
                                    allowed_roots=cfg['journal_read_roots'])
                if owner is not native and sid not in owner.collections:
                    # A row's independent TRAIN source still owns its custody
                    # and current supply. Look up just this recording.
                    if 'selected_draw_ref' in route:
                        from fresh_rails import bind_selected_features
                        bind_selected_features(owner,read(route['selected_draw_ref']))
                    owner.prepare(sample)
                check(all(native.collector(sid).ids[k]==owner.collector(sid).ids[k]==prep['binding'][k]
                          for k in ('knowledge_id','cache_id','source_policy_id')),
                      'recorded route differs from task harness or its retrieval supply')
                # Seal the reconstructed Source with current local, verified
                # custody while retaining the original decision packets/journals.
                prep=dict(local,**{k:prep[k] for k in ('P','S1') if k in prep})
                if scope=='S2':
                    projection=verified_selection(native,sample,prep,observed['S1'],activations)
                else:
                    check(scope in ('D','system'),'unexpected upstream route for a root task')
                    projection=verified_route(native,sample,prep,observed,activations)
                routes.append(projection)
            verdict,states=mat.scope(scope,owner,sample,annotation,profile['tasks'].get(scope),
                                     settings['actions_by_node'],routes=routes,scorer=scorer,sites=row.get('first_error_sites'))
        except Unknown:
            verdict,states='unresolved',[]
        # Do not turn integrity checks and model/renderer failures into row skips.
        # Keep the record in the independent roster even when it has no signal.
        return seal_material(root,scope,sample,states,verdict,binding,pin=pin,coverage=mat.coverage,first_error_ref=row.get('first_error_ref'))
    return one


def bind_recorded(owner,sample,prepared,scope,record,route,*,read,pin,allowed_roots):
    """Replay exact native journal and rebuild S1/S2 with the original capture law."""
    from cohort_io import BASE, digest, load
    from fresh_rails import bind_branches, bind_p, bind_selected_features
    from cohort_capture import sample_packet
    from transport import Unknown
    sid=sample['sample_id']; ref=record['collection_config_ref']; original=read(ref)
    check(record['schema']=='omni-original-journal-v1'
          and original.get('synthetic_fixture') is False and original.get('thinking') is False
          and set(original['stages'])=={'P','S1','S2','D'},'not a recorded native business collection')
    journal=original['stages']['S1']['journal_identity']
    check(journal['run_id']==record['journal_run_id'] and journal['attempt_id']
          and all(stage['journal_identity']==journal for stage in original['stages'].values()),
          'original stages do not share the recorded episode identity')
    allow=[Path(p) for p in allowed_roots]
    roots=[Path(p) for p in record['read_roots']]
    check(roots and all(p.is_absolute() and p==p.resolve() for p in [*allow,*roots])
          and all(any(p.is_relative_to(a) for a in allow) for p in roots),
          'original journal outside configured read roots')
    if 'selected_draw_ref' in route:
        bind_selected_features(owner,read(route['selected_draw_ref']))
    local=owner.prepare(sample)['prepared']
    check(all(local[k]==prepared[k] for k in ('reference_id','sample_id','audio_sha256','audio_object_sha256')),
          'recorded upstream does not match original audio custody')
    owner.replay_identity(sample,ref,read_roots=roots)
    if not any('fresh_capture_identity' in p for p in prepared['S1']):
        return local
    check(all('fresh_capture_identity' in p for p in prepared['S1']),
          'mixed native and sampled S1 packet laws')
    profile=read(record['capture_profile_ref'])
    check(journal['protocol_hash']==digest(profile),'original sampler profile does not match journal')
    protocol_path=BASE/'rollout-capture-contract/capture.py'
    check(pin(protocol_path)['sha256']==record['capture_protocol_ref']['sha256'],'original sampler implementation changed')
    protocol=load(protocol_path,'pg_original_capture_protocol')
    protocol.validate_profile(profile)
    s2=route['resolved_s2_packets'] if 'resolved_s2_packets' in route else [read(r) for r in route.get('s2_packet_refs',())]
    packets=prepared['S1'] if scope=='S2' else [prepared['P'],*prepared['S1'],*s2]
    by_site={(p['stage'],p['branch']):p for p in packets}
    check(len(by_site)==len(packets) and all(p['sample_id']==sid for p in packets),
          'duplicate or foreign recorded decision site')

    def transform(packet,parents):
        site=packet['stage'],packet['branch']
        if site not in by_site:
            if scope=='S2' and site[0]=='S2':
                # Local S2 has no requirement for historical S2 model output.
                return packet
            raise Unknown('missing recorded request for routed decision')
        prior=by_site[site]; meta=prior['fresh_capture_identity']
        check(meta['run_id']==journal['run_id'] and meta['attempt_id']==journal['attempt_id']
              and meta['query_id']==sid and meta['parents']==parents and meta['split']=='TRAIN',
              'recorded decision has conflicting episode or parents')
        # The recorded max_tokens is part of the journal-authenticated wire.
        # Every other transformation must be reproduced from the pinned sampler.
        result=sample_packet(packet,profile,meta,protocol,{site[0]:prior['wire']['max_tokens']})
        check(result==prior,'reconstructed native request differs from the original packet')
        return result

    adapter=owner.collector(sid).adapter
    bind_p(adapter)
    bind_branches(adapter,transform)
    return local


if __name__=='__main__':
    from multimodal_jev.local_config import load_config
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--job',type=Path,required=True)
    p.add_argument('--site',type=Path,required=True)
    a=p.parse_args()
    c,_=load_config(a.job,a.site)
    if c['schema']=='omni-shared-official-train-job-v1':
        print(seal_shared_dataset(c,c['output_root']))
    elif c['schema']=='omni-native-pg-source-job-v1':
        print(seal_source(c,c['output_root']))
    elif c['schema']=='omni-native-pg-roster-job-v1':
        print(seal_roster(c,c['output_root']))
    elif c['schema']=='omni-native-pg-capture-rosters-v1':
        result = seal_capture_rosters(c, c['output_root'])
        put(Path(c['output_root']) / 'TASK-TRAIN-SOURCES.json', result)
        print({scope: source['count'] for scope, source in result.items()})
    else:
        print(build(c,c['output_root']))
