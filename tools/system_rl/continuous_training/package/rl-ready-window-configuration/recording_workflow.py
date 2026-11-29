"""Execute a released recording DAG with the public openJiuwen workflow API.

The caller supplies stage execution. The graph never owns transport, retries,
leases, model selection or score publication. Only stage receipts traverse SDK
state; full packets and audio remain in their original store.
"""
from collections.abc import Mapping
from openjiuwen.core.workflow import End, Start, Workflow, WorkflowComponent, create_workflow_session


class Stage(WorkflowComponent):
    def __init__(self, node, execute):
        super().__init__()
        self.node = node
        self.execute = execute

    async def invoke(self, inputs, session, context):
        sid = inputs['sample_id']
        parents = {name: inputs[name] for name in self.node['needs']}
        for name, receipt in parents.items():
            if receipt['sample_id'] != sid or receipt['stage'] != name:
                raise ValueError('foreign dependency receipt')
        value = await self.execute(sid, self.node, parents)
        if not isinstance(value, Mapping):
            raise ValueError('stage returned no receipt')
        return dict(stage=self.node['id'], sample_id=sid, value=dict(value))


async def invoke_recording(release, sample_id, execute, timeout_seconds=None):
    nodes = {n['id']: n for n in release['dag']}
    if not nodes or len(nodes) != len(release['dag']) or {'start', 'end', 'sample_id'} & nodes.keys():
        raise ValueError('invalid node ids')
    remaining = set(nodes)
    while remaining:
        ready = {k for k in remaining if set(nodes[k]['needs']) <= nodes.keys() - remaining}
        if not ready:
            raise ValueError('unknown dependency or cycle')
        remaining -= ready
    flow = Workflow()
    flow.set_start_comp('start', Start(), inputs_schema={'sample_id':'${sample_id}'})
    leaves = set(nodes)
    for key,node in nodes.items():
        deps = node['needs']
        leaves.difference_update(deps)
        inputs = {d: '${' + d + '}' for d in deps}
        inputs['sample_id'] = '${start.sample_id}'
        flow.add_workflow_comp(key, Stage(node, execute), inputs_schema=inputs)
    for key,node in nodes.items():
        deps = node['needs']
        flow.add_connection(deps if len(deps)>1 else deps[0] if deps else 'start', key)
    flow.set_end_comp('end', End(), inputs_schema={k: '${' + k + '}' for k in sorted(leaves)})
    flow.add_connection(sorted(leaves) if len(leaves)>1 else next(iter(leaves)), 'end')
    from openjiuwen.core.session import WORKFLOW_EXECUTE_TIMEOUT
    envs = {WORKFLOW_EXECUTE_TIMEOUT: timeout_seconds} if timeout_seconds is not None else None
    output = await flow.invoke(inputs={'sample_id':sample_id}, session=create_workflow_session(envs=envs))
    result = output.result
    if not isinstance(result, Mapping) or not isinstance(result.get('output'), Mapping) or set(result['output']) != leaves:
        raise ValueError('openJiuwen did not finish all terminal stages')
    return result['output']


def require_offline_fixture(engine):
    from base import require
    from fixture_transport import Fixture
    require(type(getattr(engine.transport,'inner',None)) is Fixture and engine.cfg['transport']['kind']=='fixture'
            and engine.cfg['transport'].get('synthetic') is True and
            all(engine.cfg['authorization'][k] is False for k in ('model_calls','embedding_calls')),
            'WORKFLOW_OFFLINE_FIXTURE_ONLY')


def reconcile_interrupted_stage(engine,sid,key):
    """Only a journal-confirmed prior response can release an interrupted request stage."""
    from common import canonical, digest, require
    from score_support import payload
    with engine.mutex:
        saved=list(engine.rawdb.execute('SELECT id,packet,status,receipt FROM requests WHERE sample=? AND stage=?',(sid,key)))
    require(saved and engine.byid[key]['kind']=='requests','WORKFLOW_INTERRUPTED_STAGE_NEEDS_RECONCILIATION:'+key)
    for rid,raw,status,receipt in saved:
        packet=payload(raw,engine.root/'content')
        require(packet['sample_id']==sid and packet['stage']==key and packet['provider_request_id']==rid and
                digest(canonical(packet['wire']))==packet['wire_sha256'] and
                digest(canonical(dict(version=engine.version,run=engine.cfg['run_id'],sample=sid,stage=key,
                    original_request_id=packet['request_id'],wire_sha256=packet['wire_sha256'])))==rid,
                'WORKFLOW_INTERRUPTED_PACKET_DRIFT')
        if status=='known' and receipt is not None:continue
        require(status in ('intent','pending','unknown','unresolved','known'),'WORKFLOW_INTERRUPTED_REQUEST_STATE:'+status)
        # Never submit while reconciling. Persist receipt and status together through Engine.receipt.
        observed=engine.transport.reconcile(rid,packet)
        with engine.mutex,engine.db:
            engine.db.execute('UPDATE requests SET reconciles=reconciles+1 WHERE id=?',(rid,))
        require(observed['status']=='known','WORKFLOW_REQUEST_STILL_UNRESOLVED:'+key)
        engine.receipt(rid,packet,observed['result'])


async def run_diagnostic(engine, profile):
    """Single admission under the existing engine lock; keep native request custody."""
    import asyncio
    from importlib.metadata import version
    from base import checked, pin, require, save
    from evaluation_graph import base_binding
    require(profile['schema']=='heldout-openjiuwen-diagnostic-v1' and
            version('openjiuwen')==profile['sdk_version'] and
            pin(__file__)['sha256']==profile['implementation_sha256'], 'WORKFLOW_IDENTITY')
    roster=checked(engine.cfg['admission_roster'])
    require(engine.purpose=='evaluation' and engine.mode in ('live','replay','fixture') and
            roster['sample_ids']==engine.cfg['selected_sample_ids'] and len(roster['sample_ids'])==1 and
            roster['dataset']==pin(engine.paths[0]) and not engine.cfg.get('heldout_predecessor'),
            'WORKFLOW_ONE_RECORDING_ONLY')
    if engine.mode=='fixture':
        require_offline_fixture(engine)
    if engine.mode=='live':
        require(bool(base_binding(engine.release,engine.cfg)), 'WORKFLOW_BASE_WITNESS_REQUIRED')
    engine.initialize()
    sid,=roster['sample_ids']
    with engine.db:
        engine.db.execute('CREATE TABLE IF NOT EXISTS admitted(sample TEXT PRIMARY KEY,state TEXT)')
        engine.db.execute("INSERT OR IGNORE INTO admitted VALUES (?,'active')",(sid,))
    calls=[]
    async def execute(sample, node, parents):
        key=node['id']
        with engine.mutex:
            state,=engine.db.execute('SELECT status FROM tasks WHERE sample=? AND stage=?',(sample,key)).fetchone()
            if state in ('running','unresolved') and node['kind']=='requests':
                # Engine owns its exclusive run lock; the old worker is gone.
                recover=True
            else:recover=False
            if state not in ('done','pending') and not recover:
                raise ValueError('previous stage needs reconciliation: '+key+'/'+state)
            if state=='pending':
                if engine.admission_closed():
                    raise ValueError('admission closed')
                with engine.db:
                    engine.db.execute("UPDATE tasks SET status='running' WHERE sample=? AND stage=?",(sample,key))
        if recover:
            await asyncio.to_thread(reconcile_interrupted_stage,engine,sample,key)
        if state=='pending' or recover:
            # Engine.work retains the exact prepare/parse hooks, transport, lease,
            # budget, offline-label boundary and durable per-request reconciliation.
            await asyncio.to_thread(engine.work,sample,node)
        with engine.mutex:
            status,err=engine.db.execute('SELECT status,error FROM tasks WHERE sample=? AND stage=?',(sample,key)).fetchone()
        if status!='done':
            raise ValueError(f'{key}: {status}: {err}')
        calls.append(key)
        return dict(status=status)
    # On failure the durable running/unresolved state is deliberately preserved.
    await invoke_recording(engine.release,sid,execute,profile.get('timeout_seconds'))
    state=engine.ctx(sid)['stages']
    decision,=(v['output'] for k,v in state.items() if engine.byid[k]['role']=='D')
    answer=decision.get('answer')
    if not isinstance(answer,dict):
        raise ValueError('D stage did not return an answer')
    from score_support import recording_scorer
    scorer=recording_scorer(engine)
    _,valid=scorer.answer(dict(sample_id=sid,status='valid',answer=answer))
    require(valid,'D answer does not match official schema')
    verified={}
    if engine.mode=='live':
        from stream_score import verified_recording
        verified=verified_recording(engine.rawdb,engine.root,sid,state,scorer)
        require(verified['answer']==answer,'RECORDING_OFFICIAL_ANSWER_DRIFT')
    with engine.db:
        engine.db.execute("UPDATE admitted SET state='terminal' WHERE sample=?",(sid,))
    save(engine.root/'RECORDING-WORKFLOW.json',dict(sample_id=sid,system_version=engine.system_version,
         version=engine.version,status='recording_complete',live_evidence=verified,
         mode=engine.mode,sdk_version=profile['sdk_version'],runtime=engine.cfg['recording_workflow'],
         stages=calls,answer=answer,official_full_evaluation=False))
    engine.hooks.release_sample(sid)
    return engine.seal()
