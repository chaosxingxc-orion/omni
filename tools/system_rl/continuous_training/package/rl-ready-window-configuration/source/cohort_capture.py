"""Concrete original rails + DirectHTTP/ContactJournal + processor/actor capture.

No caller callback. Disabled until explicit new capture configuration. Uncertain
requests are reconciled by the existing journal; no generation retries/refills.
"""
import base64
import asyncio
import copy
import json
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
import subprocess
import sys
from cohort_io import BASE,ACL,CODE,HERE,read,raw,pin,save,require,digest,imports,load,storage


def request_once(transport,packet):
    state=transport.inspect(packet)
    if state['state']!='absent':
        result=transport.reconcile(packet['request_id'],packet)
        require(result['status']=='known','UNKNOWN: original journal reconciliation required; never resend')
        return result['result']
    return transport.submit(packet['request_id'],packet)


def sample_packet(packet,profile,identity,protocol,completion_limits=None):
    source = packet
    if completion_limits is not None:
        limit = completion_limits[packet['stage']]
        if limit != packet['wire']['max_tokens']:
            require(protocol.digest(packet['wire']) == packet['wire_sha256'], 'prepared wire SHA mismatch')
            wire = dict(packet['wire'], max_tokens=limit)
            source = dict(packet, wire=wire, wire_sha256=protocol.digest(wire))
    p=protocol.candidate(source,profile,identity)
    # Original business parsers consume the same packet schema and actual wire.
    return dict(packet,wire=p['wire'],wire_sha256=p['wire_sha256'],request_id=p['request_id'],
                fresh_capture_identity=identity,sampling_config_hash=p['sampling_config_hash'],original_packet=packet)


def labels_for(node,online,annotation):
    """Reward labels retain entity occurrence ownership and unknown-value masks."""
    slots={};owners={};unknown=set()
    ts=annotation.get('tokens');es=annotation.get('entities')
    complete=isinstance(ts,list) and isinstance(es,list)
    tokens={t['id']:t.get('surface') for t in ts or []}
    require(len(tokens)==len(ts or []),'duplicate official token ID')
    for index,entity in enumerate(es or []):
        typ=entity['type'];span=entity.get('span');slots.setdefault(typ,[]);owners.setdefault(typ,[])
        if not span or not all(i in tokens and isinstance(tokens[i],str) for i in span):
            unknown.add(typ);continue
        value=' '.join(tokens[i] for i in span)
        if not value.strip():unknown.add(typ);continue
        slots[typ].append(value)
        owners[typ].append(digest(dict(recording=annotation['recording_ref_id'],source=annotation['source_record_sha256'],entity_index=index,type=typ,span=span)))
    if node=='P':return dict(intent=annotation['gold_intent_id'])
    if node=='S1':
        return dict(present_types=[t for t in online['type_universe'] if t in slots],annotated_types=online['type_universe']) if complete else None
    if node=='S2':return dict(slots={t:slots.get(t,[]) for t in online['supplied_types']},
        value_annotation_mask={t:complete and t not in unknown for t in online['supplied_types']},
        value_occurrence_ids={t:owners.get(t,[]) for t in online['supplied_types']})
    return dict(intent=annotation['gold_intent_id'],slots=slots,joint_labels_observable=True) if complete and not unknown else None


def normalized(packet,parsed,reply,assets):
    node=packet['stage'];terminal='valid_final'
    if reply['finish_reason']=='length':terminal='model_length'
    elif parsed.get('status') not in ('valid','valid_empty','valid_nonempty') and not ('answer' in parsed and parsed['answer'] is not None):terminal='protocol_error'
    online=dict(messages=packet['wire']['messages'],audio_assets=assets)
    if node=='P':online['retrieved_candidates']=[x['label'] for x in packet['ranking']];out=dict(selected=[x['candidate_id'] for x in parsed.get('candidates',[])])
    elif node=='S1':online['type_universe']=packet['allowed_types'];out=dict(present_types=parsed.get('selected_types',[]))
    elif node=='S2':
        online['supplied_types']=packet['allowed_types'];out=dict(slots={t:[] for t in packet['allowed_types']})
        for item in parsed.get('entities',[]):
            typ=item.get('type',packet['branch']);out['slots'][typ].append(item.get('filler',item.get('value')))
    else:
        candidates=packet.get('actual_candidates',packet.get('packet',{}).get('actual_candidates'))
        values=packet.get('actual_slot_values',packet.get('packet',{}).get('actual_slot_values'))
        if candidates is None and packet.get('packet',{}).get('P') is not None:
            candidates=[x['candidate_id'] for x in packet['packet']['P']['candidates']]
        if candidates is None:
            schema=packet.get('original_packet',packet)['wire']['response_format']['json_schema']['schema']
            candidates=schema['properties']['candidate_id']['enum']
        if values is None:
            evidence=packet.get('packet',{}).get('evidence',{})
            values={}
            for branch in evidence.get('s2',[]):
                for entity in branch.get('entities',[]):values.setdefault(entity['type'],[]).append(entity.get('filler',entity.get('value')))
            require('s2' in evidence,'D actual supplied slot evidence missing')
        online.update(actual_candidates=candidates,actual_slot_values=values)
        answer=parsed.get('answer') or {};slots={}
        for e in answer.get('entities',[]):slots.setdefault(e['type'],[]).append(e.get('filler',e.get('value')))
        intent=answer.get('candidate_id',answer.get('intent'))
        if intent is None and 'scenario' in answer and 'action' in answer:intent=answer['scenario']+'_'+answer['action']
        out=dict(intent=intent,slots=slots)
    out['terminal']=terminal
    return online,out


def observed_call(packet, reply, raw_response, parse, assets, annotation, *, activation=None,
                  boundary=False):
    """Preserve the model action, its probabilities, and the adapter that generated it."""
    reply.update(request_id=packet['request_id'], wire_sha256=packet['wire_sha256'],
                 response_sha256=reply['native_response_sha256'])
    reply['receipt'] = dict(request_sha256=packet['wire_sha256'], response_sha256=reply['response_sha256'])
    value = parse(packet, reply)
    online, output = normalized(packet, value, reply, assets)
    obj = json.loads(raw_response)
    choice, = obj['choices']
    tokens = choice.get('token_ids')
    items = (choice.get('logprobs') or {}).get('content')
    require(isinstance(tokens, list) and isinstance(items, list) and len(tokens) == len(items),
            'observed sampled token/logprob coverage required')
    require(all(x['token'] == 'token_id:'+str(t) and x['logprob'] is not None and x['logprob'] != -9999
                for t, x in zip(tokens, items)), 'clamped/missing sampled probability: retain evidence, do not refill')
    require(obj.get('model') == 'qwen3-omni-30b-a3b-instruct', 'actual model mismatch')
    if not tokens:
        output['terminal'] = 'model_length' if reply['finish_reason'] == 'length' else 'protocol_error'
    item = dict(packet=packet, reply=reply, online=online, output=output, annotation=annotation,
                parse_diagnostic={key:copy.deepcopy(value[key]) for key in
                    ('status','reason','error','model_failure','provenance_status','provenance_audit_errors') if key in value},
                token_ids=tokens, behavior_logprobs=[x['logprob'] for x in items],
                prompt_token_ids=obj.get('prompt_token_ids'), raw_output=choice['message'].get('content') or '',
                usage=obj.get('usage'), envelope=reply['native_envelope'], annotation_ref=annotation.get('source'))
    if activation is not None:
        require(obj.get('omni_sampling_activation') == activation, 'unexpected adapter in observed action')
        item['sampling_activation'] = obj['omni_sampling_activation']
    if boundary:
        require(activation is not None, 'boundary requires a loaded adapter receipt')
        # Preserve the business parser result at its point of consumption.
        item['business_outcome'] = dict(status=value.get('status'), model_failure=value.get('model_failure') is True)
        if packet['stage']=='D' and value.get('answer') is not None:
            item['business_outcome']['answer'] = value['answer']
    return value, item


def selected_material(draw):
    from material import selected
    return selected(draw)[0]


def business_scope():
    return imports([BASE/'collection-dispatch-integration/automatic-successor',CODE],
        ('common','transport','direct_transport','business','content','asset_index',
         'source_policy','storage','integration','source_bridge','base','session','official_source'))


def diagnostic_targets(config,packets):
    """Bound frozen-input diagnostics before HTTP; never subsample training.

    The original order is retained, matching the existing full-logits first
    input quota. Selection cannot see current outputs, rewards or labels.
    Each retained input still receives every replicate in its original group.
    """
    spec=config.get('diagnostic_packet_selection')
    if spec is None:return packets
    from prompt_capacity import diagnostic_quotas
    quotas=diagnostic_quotas(spec)
    evidence=config.get('diagnostic_evidence_only',{})
    require(config.get('prepare_mode')=='finite_diagnostic_capture' and
            evidence.get('trainable') is False and evidence.get('input_mode')=='frozen_node_inputs' and
            config['native']['enabled'] is False and config['authorization']['native_training'] is False,
            'packet quota is only for nontraining frozen-input diagnostics')
    nodes=('P','S1','S2','D')
    seen={n:0 for n in nodes};selected=[]
    for packet in packets:
        node=packet['stage'];require(node in seen,'unknown diagnostic node')
        if seen[node]<quotas[node]:selected.append(packet);seen[node]+=1
    require(all(seen[n]==quotas[n] for n in nodes),'diagnostic selected draw lacks configured inputs')
    return selected


def lane_plan(plan, capture, routes):
    """Bind selected groups to the configured and authenticated TP4 instances."""
    lanes = capture['lanes']
    route_only = capture.get('native_route_evidence') is True and capture.get('native_workflow_ref')
    window = plan.get('sampled_window_ref') or plan.get('native_route_roster_ref')
    width = (1, 2) if window else (2,)
    dedicated = capture.get('dedicated_finite_lane')
    require(len(lanes) in width and len(lanes) == len(set(lanes)) and
            ((set(lanes) <= set(routes) if route_only else set(lanes) == set(routes))
             if dedicated is None else lanes == [dedicated] and dedicated in routes),
            'configured physical lanes must match the authenticated routes')
    require(set(capture['lane_transports']) == set(lanes) and
            all(routes[name]['endpoint'] == capture['lane_transports'][name]['remote_endpoint']
                for name in lanes), 'physical lane destination differs from activation')
    indices = [draw['draw_index'] for draw in plan['draws']]
    require(indices and indices == list(range(len(indices))), 'capture draw indices are not contiguous')
    if not window:
        require(len(indices) == len(lanes), 'bounded capture requires one group per lane')
    require(len({capture['lane_transports'][name]['local_endpoint'] for name in lanes}) == len(lanes),
            'TP4 lanes must have distinct local endpoints')
    return {index: lanes[index % len(lanes)] for index in indices}


def episode_concurrency(config, plan, lane, replicates):
    capture = config['capture']
    settings = capture.get('episode_concurrency')
    if settings is None:
        return 1
    require((plan.get('sampled_window_ref') or plan.get('native_route_roster_ref')) and lane is not None and
            set(settings) == set(capture['lanes']),
            'episode concurrency requires an explicit formal TP4 lane profile')
    mode=capture.get('dispatch_unit','recording')
    require(mode in ('recording','training_batch','workflow_batch'),'unknown rollout dispatch unit')
    limit=replicates if mode=='recording' else len(plan['draws'])*replicates
    require(all(type(n) is int and n>=1 and (mode!='recording' or n<=limit) for n in settings.values()),
            'invalid per-lane in-flight capacity')
    return settings[lane]


def complete_wave(episodes, concurrency):
    """Finish CPU admission, run only HTTP concurrently, parse in original order."""
    if concurrency == 1:
        return [finish(request_once(transport, packet)) for transport, packet, finish in episodes]
    replies = {}
    new = {}
    for i, (transport, packet, _) in enumerate(episodes):
        if transport.inspect(packet)['state'] == 'absent':
            new[i] = (transport, packet)
        else:
            # Resolve every old intent before submitting any fresh work in
            # this wave. A crash after admission is not a request outcome.
            replies[i] = request_once(transport, packet)
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        requests = {i:pool.submit(request_once, transport, packet) for i,(transport,packet) in new.items()}
        for i, request in requests.items():
            replies[i] = request.result()
    return [finish(replies[i]) for i, (_, _, finish) in enumerate(episodes)]


def dispatch_draws(draws,prepare,concurrency,unit,*,prepare_ahead=False):
    """Schedule a policy window and overlap HTTP with ordered result handling."""
    if unit=='recording':
        for draw in draws:
            pending=[]
            for item in prepare(draw):
                pending.append(item)
                if len(pending)==concurrency:
                    for (_,store),result in zip(pending,complete_wave([p for p,_ in pending],concurrency),strict=True):store(result)
                    pending.clear()
            if pending:
                for (_,store),result in zip(pending,complete_wave([p for p,_ in pending],concurrency),strict=True):store(result)
        return
    require(unit=='training_batch' and concurrency>=1,'wrong training dispatch mode')
    # Prepare all lane-owned requests, reconciling every old intent before
    # any new contact. This also handles partial groups and the last short batch.
    metrics = dict(fresh_requests=0, reconciled_requests=0, completed_requests=0,
                   result_processing_seconds=0.)
    prepare_started = time.monotonic()
    seen=set()
    def pending():
        for draw in draws:
            for (transport,packet,finish),store in prepare(draw):
                rid=packet['request_id']
                require(rid not in seen,'duplicate request in training batch')
                seen.add(rid)
                if transport.inspect(packet)['state']=='absent':
                    metrics['fresh_requests'] += 1
                    yield transport,packet,finish,store
                else:
                    require(not prepare_ahead, 'fresh dispatch found an existing request')
                    store(finish(request_once(transport,packet)))
                    metrics['reconciled_requests'] += 1
    remaining=pending()
    if not prepare_ahead:
        # Recovery must reconcile the entire window before any new contact.
        remaining=iter(list(remaining))
    dispatch_started = time.monotonic()
    metrics['prepare_seconds'] = dispatch_started - prepare_started
    metrics['inflight_limit'] = concurrency
    first_submit=None
    preparation=0.
    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        active={}
        def fill():
            nonlocal first_submit,preparation
            while len(active)<concurrency:
                started=time.monotonic()
                job=next(remaining,None)
                preparation+=time.monotonic()-started
                if job is None:break
                transport,packet,finish,store=job
                if first_submit is None:first_submit=time.monotonic()
                active[pool.submit(request_once,transport,packet)]=finish,store
        fill()
        while active:
            ready,_=wait(active,return_when=FIRST_COMPLETED)
            results=[]
            for future in ready:
                finish,store=active.pop(future);results.append((finish,store,future.result()))
            # ContactJournal and the global ledger have committed these replies.
            # Hand the vacant slots back to HTTP before the single writer parses
            # responses and publishes groups. At most one completion wave is
            # buffered beyond the configured in-flight limit.
            fill()
            processing_started = time.monotonic()
            for finish,store,reply in results:
                store(finish(reply))
                metrics['completed_requests'] += 1
            metrics['result_processing_seconds'] += time.monotonic() - processing_started
    metrics['dispatch_to_group_seconds'] = time.monotonic() - dispatch_started
    if prepare_ahead:
        metrics['preparation_overlapped_seconds']=preparation
        if first_submit is not None:
            metrics['first_submit_seconds']=first_submit-prepare_started
            metrics['dispatch_to_group_seconds']=time.monotonic()-first_submit
    return metrics


def dispatch_workflows(workflows, concurrency):
    """Batch ready workflow stages while the lane owns all mutable session state."""
    started = time.monotonic()
    active = list(workflows)
    setup_seconds = time.monotonic() - started
    metrics = []
    while active:
        stage_started = time.monotonic()
        frontier = []
        for workflow, store, response in active:
            try:
                stage = workflow.send(response)
            except StopIteration as done:
                store(done.value)
            else:
                frontier.append((workflow, store, stage, [None] * len(stage)))

        def prepare(entry):
            _, _, stage, replies = entry
            next_reply = 0
            arrived = {}
            for index, (transport, packet, _) in enumerate(stage):
                def store(reply, index=index):
                    nonlocal next_reply
                    arrived[index] = reply
                    while next_reply in arrived:
                        r = arrived.pop(next_reply)
                        replies[next_reply] = stage[next_reply][2](r)
                        next_reply += 1

                yield (transport, packet, lambda reply: reply), store

        if frontier:
            stage_ready_seconds = time.monotonic() - stage_started
            metrics.append(dict(dispatch_draws(frontier, prepare, concurrency, 'training_batch'),
                                stage_ready_seconds=stage_ready_seconds))
        active = [(workflow, store, replies) for workflow, store, _, replies in frontier]
    return dict(workflow_setup_seconds=setup_seconds, workflow_stages=metrics,
                workflow_seconds=time.monotonic() - started)


SYSTEM_DAG = (
    ('P', ()), ('S1', ()), ('S2', ('S1',)), ('D', ('P', 'S1', 'S2')),
)


def native_workflow(ref, root):
    """Resolve the same SDK entry as evaluation before opening the request ledger."""
    from importlib.metadata import version
    profile = read(ref)
    require(profile['schema']=='omni-train-openjiuwen-v1' and
            type(profile['timeout_seconds']) is int and profile['timeout_seconds']>0 and
            type(profile['episodes_in_flight']) is int and profile['episodes_in_flight']>0 and
            version('openjiuwen')==profile['sdk_version'], 'wrong TRAIN workflow configuration or SDK')
    path = BASE/'collection-dispatch-integration/production-pipeline-next-version-v1/recording_workflow.py'
    require(pin(path)['sha256']==profile['implementation_sha256'], 'TRAIN workflow implementation drift')
    from openjiuwen.core.common.logging.log_config import configure_log_config
    configure_log_config(dict(profile.get('logging', {}), log_path=str(root/'environment'/'openjiuwen')))
    invoke = load(path, 'omni_train_recording_workflow').invoke_recording
    graph = dict(dag=[dict(id=node, needs=list(parents)) for node,parents in SYSTEM_DAG])
    return profile, invoke, graph


class DemandGate:
    """Work-conserving per-lane admission of SDK-ready calls; no packet rewriting."""

    def __init__(self, limit, config):
        from collections import Counter, defaultdict, deque
        self.limit, self.config = limit, config
        self.pending = defaultdict(deque)
        self.running, self.recordings, self.grants = {}, Counter(), Counter()
        self.next_read = 0.
        self.demand = {n:v*config['lookahead_packages'] for n,v in config['targets'].items()}
        self.rate = dict.fromkeys(self.demand, 1.)
        self.parents = dict(SYSTEM_DAG)
        self.parents['system'] = ('P','S1','S2','D')

    def refresh(self):
        if time.monotonic() < self.next_read:
            return
        self.next_read = time.monotonic()+self.config['feedback_interval_seconds']
        p = Path(self.config['path'])
        require(p.is_absolute() and p==p.resolve(), 'redirected TRAIN demand')
        try:
            value=json.loads(p.read_bytes())
        except FileNotFoundError:
            return
        demand,rate=value['demand'],value['yield_rate']
        require(value['anchor']==self.config['anchor'] and set(demand)==set(rate)==set(self.demand)
                and all(type(v) is int and v>=0 for v in demand.values())
                and all(type(v) in (float,int) and 0<v<=1 for v in rate.values()), 'foreign TRAIN demand')
        self.demand,self.rate=demand,rate

    def pump(self):
        while len(self.running)<self.limit:
            stages = [n for n,q in self.pending.items() if q]
            if not stages:
                return
            def priority(stage):
                active = sum(n==stage for n,_ in self.recordings)
                # Prefer an available child directly. When it cannot run, give
                # its parents the same deficit discounted by dependency distance.
                needs = [self.demand[n]/self.rate[n]/(1+active) for n in self.demand if n==stage]
                for n in self.demand:
                    if stage in self.parents[n]:
                        needs.append(self.demand[n]/self.rate[n]/(2+active))
                return max(needs,default=0)
            node=max(stages,key=lambda n:(priority(n),-self.pending[n][0][0]))
            _,key,rid=self.pending[node].popleft()
            if key.cancelled():
                continue
            self.running[key]=(node,rid)
            self.recordings[node,rid]+=1
            self.grants[node]+=1
            key.set_result(None)

    async def acquire(self, stage, rid):
        self.refresh()
        key=asyncio.get_running_loop().create_future()
        self.pending[stage].append((time.monotonic_ns(),key,rid))
        self.pump()
        try:
            await key
        except BaseException:
            self.release(key)
            raise
        return key

    def release(self, key):
        scope=self.running.pop(key,None)
        if scope is not None:
            self.recordings[scope]-=1
            if self.recordings[scope]==0:
                del self.recordings[scope]
        self.pump()



def dispatch_native_workflows(workflows, concurrency, runtime, *, demand=None):
    """The SDK admits stages. Only the original journaled transport sends HTTP."""
    profile, invoke, graph = runtime
    started = time.monotonic()
    requests = 0
    completed = 0
    preparation_seconds = 0.0
    first_submit = None

    gate = DemandGate(concurrency,demand) if demand else None

    async def run(pool):
        nonlocal requests, completed, first_submit, preparation_seconds
        loop = asyncio.get_running_loop()
        limit = asyncio.Semaphore(concurrency)
        submitted = asyncio.Event()
        failure = None

        async def episode(work):
            nonlocal requests, completed, failure
            sample_id, pipeline, admit, consume, transport, close, store = work
            skipped=set()
            early=getattr(pipeline,"first_error",None)
            async def contact(packet):
                nonlocal requests, first_submit
                key = await gate.acquire(packet['stage'],sample_id) if gate else await limit.acquire()
                try:
                    if failure is not None:
                        raise failure
                    admit(packet)
                    if first_submit is None:
                        first_submit = time.monotonic()
                        submitted.set()
                    requests += 1
                    return await loop.run_in_executor(pool, request_once, transport, packet)
                finally:
                    if gate:
                        gate.release(key)
                    else:
                        limit.release()

            async def execute(sid, node, parents):
                nonlocal failure
                try:
                    stage = node['id']
                    require(sid==sample_id and set(parents)==set(node['needs']), 'foreign TRAIN stage')
                    if early and stage in ('S2','D') and early()['status']!='pass':
                        skipped.add(stage)
                        return dict(requests=0, skipped=True)
                    calls = pipeline.calls(stage)
                    # Join all already submitted work before surfacing a failure.
                    replies = await asyncio.gather(*(contact(p) for p,_ in calls), return_exceptions=True)
                    for reply in replies:
                        if isinstance(reply, BaseException):
                            raise reply
                    for (packet, parser), reply in zip(calls,replies,strict=True):
                        consume(packet,parser,reply)
                    pipeline.accept(stage, [p for p,_ in calls], replies)
                    return dict(requests=len(calls))
                except Exception as exc:
                    if failure is None:
                        failure = exc
                    raise

            execution_graph=graph
            if early:
                # Both independent roots run concurrently. S2 must observe the
                # result of both to avoid issuing a doomed extraction.
                execution_graph=dict(graph,dag=[dict(n,needs=['P','S1']) if n['id']=='S2' else n for n in graph['dag']])
            await invoke(execution_graph, sample_id, execute, profile['timeout_seconds'])
            require(set(pipeline.stages)|skipped>=dict(SYSTEM_DAG).keys(), 'openJiuwen left an unfinished TRAIN stage')
            store(close())
            completed += 1

        remaining = iter(workflows)
        active = {}
        exhausted = False

        async def supervise(work):
            nonlocal failure
            try:
                await episode(work)
            except Exception as exc:
                if failure is None:
                    failure = exc
                raise failure

        try:
            while not exhausted or active:
                if failure is not None:
                    raise failure
                if not exhausted and len(active) < profile['episodes_in_flight']:
                    t = time.monotonic()
                    try:
                        work = next(remaining)
                    except StopIteration:
                        exhausted = True
                    finally:
                        preparation_seconds += time.monotonic() - t
                    if not exhausted:
                        job = asyncio.create_task(supervise(work))
                        active[job] = None
                        if first_submit is None:
                            # SDK admission uses nested tasks. Wait for the first
                            # actual executor handoff before preparing the next input.
                            handoff = asyncio.create_task(submitted.wait())
                            try:
                                await asyncio.wait((job, handoff), return_when=asyncio.FIRST_COMPLETED)
                                if job.done():
                                    job.result()
                                    del active[job]
                            finally:
                                handoff.cancel()
                                await asyncio.gather(handoff, return_exceptions=True)
                        else:
                            await asyncio.sleep(0)
                        continue
                if active:
                    finished, _ = await asyncio.wait(active, return_when=asyncio.FIRST_COMPLETED)
                    for job in finished:
                        job.result()
                        del active[job]
        except BaseException as exc:
            if failure is None:
                failure = exc
            # Do not cancel an HTTP task whose request may be in the ledger.
            await asyncio.gather(*active, return_exceptions=True)
            if isinstance(exc, Exception):
                raise failure
            raise

    with ThreadPoolExecutor(max_workers=concurrency) as pool:
        asyncio.run(run(pool))
    return dict(workflow_seconds=time.monotonic()-started, workflow_episodes=completed,
                workflow_requests=requests, inflight_limit=concurrency,
                grants_by_node=dict(gate.grants) if gate else None,
                workflow_preparation_seconds=preparation_seconds,
                workflow_first_submit_seconds=None if first_submit is None else first_submit-started)


def admitted_routes(current, endpoint, profile, sampled, *, boundary=None):
    from bounded_tp4 import isolated_boundary_routes, validate_routes
    from publication import validate_publication
    if current['kind']=='branch_initial':
        pub=read(current['admission_ref'])
        require(sampled and pub['status']=='published_for_fresh_sampling' and
                pub['initial_publication_ref']==current['publication_ref'] and
                pub['assets']==current['assets'] and pub['artifact_version']==current['version'],
                'initial adapter has no matching training admission')
    else:
        pub=validate_publication(current['publication_ref'])
        if pub['status']=='candidate_for_updated_parity':
            require(boundary in ('D','system') and sampled,
                    'unpublished candidate cannot enter a training or ordinary inference window')
            return isolated_boundary_routes(pub,endpoint,profile)
    return validate_routes(pub,endpoint,profile,sampled=sampled)


def prepared_annotations(root, config, plan):
    # Older controllers validated labels without returning a batch receipt.
    marker=root.parent/'PREPARED.json'
    if not (plan.get('sampled_window_ref') or plan.get('native_route_roster_ref')) or not marker.is_file():
        return None
    prepared=read(pin(marker))
    if 'annotation_batch_ref' not in prepared:
        return None
    ref=prepared['annotation_batch_ref']
    require(Path(ref['path'])==root/'ANNOTATION-BATCH.json','annotation batch outside selected cohort')
    batch=read(ref)
    require(batch['selected_ref']==prepared['selected']==pin(root/'SELECTED.json') and
            batch['source_ref']==config['capture']['official_source_config_ref'] and
            prepared['input']==pin(root/'INPUT.json'),'annotation source or window differs')
    records=[draw['record']['recording_ref_id'] for draw in plan['draws']]
    require([item['recording_ref_id'] for item in batch['rows']]==records,
            'annotation recording or order differs')
    return batch['rows']


def prepare_system_roots(config, draw, annotation, ep, identity):
    """Prepare both roots without contacting a model."""
    from business import Session
    from rails import bind_selected_features, session_for

    session = session_for(Session, config['capture'], ep, identity)
    bind_selected_features(session, draw)
    sample = selected_sample(draw, session)
    if config['capture'].get('native_route_evidence'):
        check_system_input_custody(session, sample)
    prepared = session.prepare(sample)['prepared']
    event = session.retrieve(sample)
    # Native route evidence measures the current system on TRAIN. A retrieval
    # miss belongs to that evidence and must not fail unrelated recordings.
    if config.get('prepare_mode') != 'domain_boundary_acquisition' and not config['capture'].get('native_route_evidence'):
        require(annotation['gold_intent_id'] in event['actual_returned_ranked_intent_ids'],
                'retrieval changed from admitted screen; no ineligible/refill')
    return session, sample, prepared, event


def boundary_system_context(sample, prepared, event):
    return dict(scope='system',recording=sample['reference_id'],
                audio=prepared['audio_sha256'],transport_audio=prepared['transport_audio_sha256'],
                binding={k:prepared['binding'][k] for k in ('knowledge_id','cache_id','source_policy_id')},
                returned_intents=event['actual_returned_ranked_intent_ids'])


def boundary_context(context, packets):
    root_wires = sorted([p['stage'],p['wire_sha256']] for p in packets)
    if context['scope']=='D':
        require(root_wires==[['D',context['wire']]], 'D boundary needs exactly one frozen request')
    else:
        require(sum(node=='P' for node,_ in root_wires)==1 and
                any(node=='S1' for node,_ in root_wires) and
                all(node in ('P','S1') for node,_ in root_wires), 'incomplete system boundary roots')
    return dict(context,root_wires=root_wires)


def boundary_d_seed(context):
    return int(digest(dict(wire=context['wire'], source=context['frozen_source']))[:15],16)


def boundary_d_wire(packet, context, capture, protocol, identity):
    """Keep the request body independent of the arm's request/journal identity."""
    profile = read(capture.get('native_d_profile_ref') or capture['profile_ref'])
    return sample_packet(packet,profile,dict(identity,seed=boundary_d_seed(context)),protocol,
                         capture.get('completion_tokens_by_node'))


def restore_native_boundary_d(session, draw):
    """Open a closed openJiuwen decision in the current harness, with read-only evidence."""
    from business import BASE as business_root
    from official_source import source as validated_source

    record = draw['record']
    ref = record['online']['native_d_input']
    spec = read(ref)
    require(set(spec)=={'schema','prepared_ref','closure_ref','collection_ref','d_config_ref','packet_ref'}
            and spec['schema']=='omni-frozen-native-d-input-v1', 'invalid frozen native D input')
    prepared, closure, collection, config, captured = (
        read(spec[k]) for k in ('prepared_ref','closure_ref','collection_ref','d_config_ref','packet_ref'))
    sid = record['sample_id']
    require(prepared['sample_id']==captured['sample_id']==sid
            and prepared['reference_id']==record['recording_ref_id']
            and captured['stage']=='D' and captured['original_packet']['stage']=='D'
            and captured['fresh_capture_identity']['split']=='TRAIN'
            and collection['synthetic_fixture'] is False and collection['thinking'] is False
            and closure['status']=='CLOSED_IMMUTABLE' and closure['split']=='train'
            and closure['watermark']['recordings']==1
            and closure['journal_identities']=={n:v['journal_identity'] for n,v in collection['stages'].items()}
            and all(j['run_id']==captured['fresh_capture_identity']['run_id']
                    and j['attempt_id']==captured['fresh_capture_identity']['episode_id']
                    for j in closure['journal_identities'].values())
            and config['collection_pin']==spec['closure_ref'],
            'frozen native D input does not bind the recorded TRAIN episode')
    episode = Path(spec['packet_ref']['path']).parent
    require(episode==episode.resolve() and
            Path(ref['path'])==Path(ref['path']).resolve() and
            Path(spec['packet_ref']['path'])==episode/(captured['request_id']+'.packet.json') and
            Path(spec['collection_ref']['path'])==episode/'NATIVE-ROUTE-COLLECTION.json' and
            all(Path(spec[k]['path']).is_relative_to(episode/'business')
                and Path(spec[k]['path'])==Path(spec[k]['path']).resolve()
                for k in ('prepared_ref','closure_ref','d_config_ref')) and
            Path(collection['output_root'])==episode/'business',
            'frozen native D input redirected outside its original episode')
    sample = selected_sample(draw,session)
    local = session.prepare(sample)['prepared']
    proof = read(prepared['source_proof_ref'])
    require(all(prepared[k]==local[k] for k in
                ('sample_id','reference_id','audio_sha256','audio_object_sha256','transport_audio_sha256')) and
            all(proof[k]==sample[k] for k in ('reference_id','source_id','source_record_sha256')) and
            digest(collection)==prepared['binding']['config_version'] and
            prepared['binding']==closure['configured_binding'] and
            all(prepared['binding'][k]==local['binding'][k] for k in ('knowledge_id','cache_id','source_policy_id')),
            'frozen native D input does not match current audio and knowledge custody')
    collector = copy.copy(session.collector(sid))
    collector.ids = prepared['binding']
    collector.version = prepared['binding']['config_version']
    collector.policy_seal = read(collection['source_policy']['complete'])
    collector.cfg = dict(collection, output_root=str(session.root),
                         readonly_roots=list(dict.fromkeys([*collector.cfg['readonly_roots'],str(episode)])))
    collector.reader = session.original.Reader([*collector.cfg['readonly_roots'],str(session.root)])
    # The existing Source verifies the closed branch receipts and the original
    # runtime must reproduce the exact model request, including audio bytes.
    path = spec['d_config_ref']['path']
    source = validated_source(collector,path,prepared,None,config['machine_validation_pin'],business_root)
    runtime = session.dmodule.factory(collector,path,source=source)
    original = runtime.request(runtime.prepare_recording(sid))
    expected = captured['original_packet']
    require(original==expected, 'frozen native D request changed on replay: '+
            ', '.join(sorted(k for k in set(original)|set(expected) if original.get(k)!=expected.get(k))))
    return original, runtime, spec['closure_ref']['sha256']


def prepare_boundary_d(session, draw):
    from material import hydrate_packets, selected
    from rails import bind_selected_features, bind_selected_prepared

    if 'native_d_input' in draw['record']['online']:
        bind_selected_features(session,draw)
        original,runtime,closure = restore_native_boundary_d(session,draw)
        targets,runtimes = [original],{original['request_id']:(runtime,original)}
    else:
        bind_selected_prepared(session,draw)
        sample = selected_sample(draw,session)
        session.prepare(sample)
        targets,runtimes,closure = legacy_boundary_d(session,draw,hydrate_packets,selected)
    original, = targets
    context = dict(scope='D',recording=draw['record']['recording_ref_id'],
                   frozen_source=closure,wire=original['wire_sha256'])
    return targets, runtimes, context


def legacy_boundary_d(session, draw, hydrate_packets, selected):
    packets, evidence = selected(draw)
    original, = [p for p in packets if p['stage']=='D']
    source, = [v['output'] for v in evidence.values() if isinstance(v.get('output'),dict)
               and 'closure' in v['output'] and 'prepared' in v['output']]
    runtimes = {}
    targets = hydrate_packets(session,draw,[original],d_runtimes=runtimes)
    require(len(targets)==1 and targets[0]['sample_id']==draw['record']['sample_id'],
            'foreign frozen D request')
    return targets, runtimes, source['closure']['sha256']


def check_system_input_custody(session, sample):
    """Resolve pinned features before the native workflow can submit model calls."""
    sid, rid = sample['sample_id'], sample['reference_id']
    if rid in session.vector_overlays:
        # bind_selected_features has already verified the original vector,
        # task binding and audio identity.
        return
    entry = (session.read(session.spec['cache_entry']) if rid in session.spec['cached_references']
             else session.index.get('vectors', rid, True))
    require(entry is not None, 'TRAIN DAG feature preparation pending: missing frozen vector')
    vector = (entry if isinstance(entry,dict) else entry[0]).get('vector')
    if vector is not None:
        path = Path(vector['path'])
        require(path.is_file() and ('bytes' not in vector or path.stat().st_size==vector['bytes']),
                'TRAIN DAG feature preparation pending: missing pinned vector object')
    if sid == session.frozen_ready['sample_id']:
        return
    custody = session.index.get('custody', sid, True)
    require(custody is not None, 'TRAIN DAG feature preparation pending: missing frozen audio custody')
    ref = custody[0]['audio_ref']
    path = Path(ref['path'])
    require(path.is_file() and ('bytes' not in ref or path.stat().st_size==ref['bytes']),
            'TRAIN DAG feature preparation pending: missing pinned audio object')


def seal_native_parents(ep, session, draw, prepared, packets, items, *, profile_ref, protocol_ref):
    """Publish read-only route evidence from replies the existing workflow consumed."""
    scope = tuple(packets)
    require(scope in (('S1',), ('P','S1','S2')) and not session.spec['synthetic'],
            'native route evidence requires a real workflow prefix')
    sid = prepared['sample_id']
    require(draw['record']['sample_id']==sid and draw['record']['recording_ref_id']==prepared['reference_id'],
            'native route evidence belongs to a different TRAIN drawing')
    by_id = {item['packet']['request_id']:item for item in items}
    require(len(by_id)==len(items) and packets['S1'], 'incomplete or duplicated workflow decisions')
    if 'P' in packets:
        require(len(packets['P'])==1, 'workflow must have one P decision')
    observed, refs = {}, {}
    for stage, nodes in packets.items():
        observed[stage], refs[stage] = {}, []
        for p in nodes:
            rid=p['request_id']; item=by_id[rid]; reply=item['reply']; envelope=reply['native_envelope']
            require(item['packet']==p and p['sample_id']==sid and p['stage']==stage
                    and rid==envelope['request_id'] and stage==envelope['stage']
                    and rid not in observed[stage], 'native route evidence differs from consumed request')
            if reply['finish_reason']!='stop' or item['output']['terminal']!='valid_final':
                # A completed, invalid answer is not a valid parent and is not
                # relabelled as an empty branch. Keep its original call journal.
                return None
            ref=item['native_packet_ref']
            require(Path(ref['path'])==ep/(rid+'.packet.json'), 'sealed packet outside episode')
            refs[stage].append(ref); observed[stage][rid]=envelope

    def immutable(name, value):
        path=ep/name
        if path.exists():
            ref=pin(path)
            require(read(ref)==value, 'sealed TRAIN route evidence changed: '+name)
            return ref
        return save(path,value)

    collector=session.collector(sid)
    journal=collector.cfg['stages']['S1']['journal_identity']
    require(all(v['journal_identity']==journal for v in collector.cfg['stages'].values())
            and all(p['fresh_capture_identity']['split']=='TRAIN'
                    and p['fresh_capture_identity']['run_id']==journal['run_id']
                    and p['fresh_capture_identity']['attempt_id']==journal['attempt_id']
                    for state in packets.values() for p in state),'foreign TRAIN episode')
    clock=immutable('NATIVE-ROUTE-JOURNAL.json',dict(schema='omni-original-journal-v1',
        journal_run_id=journal['run_id'],collection_config_ref=immutable('NATIVE-ROUTE-COLLECTION.json',collector.cfg),
        capture_profile_ref=profile_ref,capture_protocol_ref=protocol_ref,read_roots=[str(ep)]))
    # The packet files already contain the audio wire. Save their handles here;
    # the candidate materializer will resolve the exact packets only once.
    head={k:prepared[k] for k in ('schema','sample_id','reference_id','recording','binding',
        'source_proof_ref','original_audio_ref','audio_sha256','audio_object_sha256','transport_audio_sha256')}
    return immutable('NATIVE-ROUTE-'+('S1' if scope==('S1',) else 'PS2')+'.json',dict(
        schema='omni-native-parent-witness-v1',split='TRAIN',sample_id=sid,reference_id=prepared['reference_id'],
        prepared=head,packets=refs,observed=observed,business_ref=pin(ep/'BUSINESS.json'),original_journal_ref=clock,
        selected_draw_ref=immutable('NATIVE-ROUTE-DRAW.json',draw)))


def capture(config,root,*,execution_enabled=False,lease=None,draw_index=None,lane=None,prepare_ahead=False):
    """Real generation via the existing DirectHTTP protocol; actor capture later."""
    root=Path(root);require(execution_enabled is True,'capture disabled')
    require((root/'SELECTED.json').exists(),'prepare single input first')
    require(read(pin(root/'INPUT.json'))==config,'input changed after prepare')
    c=config['capture'];storage(root,c['runtime_storage_budget_bytes'])
    plan=read(pin(root/'SELECTED.json'));learning=read(config['learning_config_ref']);clock=read(pin(root/'RESERVED-CLOCK.json'))
    from policy import validate
    current,reference=validate(config['policy'],learning,clock)
    require(c['unknown']=='journal_reconcile_never_resend' and c['retry'] is False,'no replay/refill')
    protocol=load(BASE/'rollout-capture-contract/capture.py','fresh_original_capture_protocol')
    profile=read(c['profile_ref']);protocol.validate_profile(profile)
    route_evidence=c.get('native_route_evidence',False)
    boundary_scope=c.get('native_boundary_scope')
    if boundary_scope is not None:
        scope=config.get('rollout_scope',config['sampling']['scope'])
        require(config.get('finite_capture') and boundary_scope in ('D','system') and
                ((boundary_scope=='system' and scope=='system' and route_evidence) or
                 (boundary_scope=='D' and scope=='node')),
                'boundary capture requires one registered native decision per TRAIN recording')
    require(type(route_evidence) is bool and (not route_evidence or
            config.get('rollout_scope',config['sampling']['scope'])=='system'),
            'parent evidence export requires a configured system workflow')
    protocol_ref=pin(BASE/'rollout-capture-contract/capture.py') if route_evidence else None
    d_profile = profile
    if 'native_d_profile_ref' in c:
        require(route_evidence or boundary_scope=='D',
                'D profile requires native route evidence or a frozen D boundary')
        d_profile = read(c['native_d_profile_ref'])
        protocol.validate_profile(d_profile)
        require({k: v for k, v in d_profile.items() if k != 'output_contract'} ==
                {k: v for k, v in profile.items() if k != 'output_contract'},
                'D profile may only change the output contract')
        require(protocol.output_contract_mode(d_profile, 'D') in (protocol.SCHEMA_PROMPT, protocol.SCHEMA_USER),
                'D profile requires the native JSON prompt contract')
    require(c['endpoint_policy_ref']==config['policy']['runtime_evidence_ref'],'endpoint must be the witnessed published policy')
    runtime_evidence=read(c['endpoint_policy_ref'])
    base_transport=read(c['transport_config_ref'])
    routes=None
    window = plan.get('sampled_window_ref') or plan.get('native_route_roster_ref')
    if runtime_evidence.get('schema') in ('omni-bounded-tp4-endpoints-v1','continuous-training-endpoints-v1'):
        routes=admitted_routes(current,c['endpoint_policy_ref'],profile,bool(window),boundary=boundary_scope)
        require(c.get('dedicated_finite_lane') is None or config.get('finite_capture'),
                'dedicated lane routing requires finite registration')
        assignments=lane_plan(plan,c,routes)
    else:
        require(runtime_evidence['target_http_sampling_supported'] is True and runtime_evidence['observed_token_ids_and_logprobs'] is True,'actual target HTTP token/probability protocol not witnessed')
        require(runtime_evidence['endpoint']==base_transport['endpoint'] and runtime_evidence['engine_required']==profile['engine_required'] and runtime_evidence['sampling']==profile['sampling'],'effective behavior engine/distribution not authenticated')
    sampling_activations = {}
    if (config.get('finite_capture') and current['kind'] == 'checkpoint') or route_evidence or boundary_scope:
        require(runtime_evidence['schema'] == 'continuous-training-endpoints-v1', 'FINITE_CHECKPOINT_ENDPOINTS')
        if route_evidence or boundary_scope:
            weights,=[a for a in current['assets'] if Path(a['path']).name=='adapter_model.safetensors']
        for name in c['lanes']:
            activation_ref = read(runtime_evidence['lanes'][name])['activation_ref']
            active = read(activation_ref)
            if route_evidence or boundary_scope:
                require(active['fixture'] is active['base'] is False and active['policy_version']==current['version']
                        and type(active['adapter_id']) is int and active['adapter_id']>0
                        and active['weights_ref']['sha256']==weights['sha256'],
                        'TRAIN route export must bind the observed LoRA')
            sampling_activations[name] = dict(
                activation_sha256=activation_ref['sha256'], adapter_id=active['adapter_id'],
                policy_version=active['policy_version'], adapter_sha256=active['weights_ref']['sha256'])
    require(draw_index is None or (lane is None and routes is not None and
                type(draw_index) is int and draw_index in assignments),
            'partial capture requires a bound TP4 draw')
    require(lane is None or (routes is not None and window and lane in routes),
            'lane capture requires a frozen sampled TRAIN window')
    require(read(pin(root/'CONSUMER.json'))['sampling_distribution']==profile['sampling'],'consumer behavior distribution differs from actual sampler')
    mapping=read(read(pin(root/'CONSUMER.json'))['recording_map_ref'])
    origins={r['recording_ref_id']:r for r in mapping['records']}
    early_rule=c.get('first_error')
    if early_rule is not None:
        from train_first_error import validate
        validate(early_rule)
        require(route_evidence and not boundary_scope and c.get('native_workflow_ref')
                and config['finite_capture']['admission']=='native_route_evidence','first-error is TRAIN mining only')
        keys=[(draw['record']['sample_id'],draw['record']['recording_ref_id']) for draw in plan['draws']]
        require(len(set(keys))==len(keys),'duplicate TRAIN recording in first-error window')
    replicates=1 if boundary_scope or early_rule else learning['kernel']['G']
    boundary_inputs = (read(pin(root/'BOUNDARY-INPUTS.json'))['recordings']
                       if boundary_scope is not None else {})
    concurrency=episode_concurrency(config,plan,lane,replicates)
    unit = c.get('dispatch_unit', 'recording')
    batch_dispatch = unit == 'training_batch'
    workflow_batch = unit == 'workflow_batch'
    sdk = native_workflow(c['native_workflow_ref'], root) if c.get('native_workflow_ref') else None
    require(not sdk or (workflow_batch and route_evidence), 'TRAIN SDK requires DAG evidence batching')
    if batch_dispatch or workflow_batch:
        require(window and lane is not None, 'batch dispatch requires a sampled lane')
    from official import sources
    from contextlib import nullcontext
    prepared_rows=prepared_annotations(root,config,plan)
    source_context=sources(config) if prepared_rows is None else nullcontext((None,None))
    with source_context as (official_sources,_), business_scope():
        from direct_transport import DirectHTTP
        require(not sampling_activations or getattr(DirectHTTP,'verifies_sampling_activation',False),
                'finite successor requires an adapter-verifying transport in the frozen release')
        from business import Session
        screened_parsers = {}
        outcomes = {}
        # Shared asset index remains ORIGINAL. Each episode owns isolated mutable
        # business state; duplicate query draws cannot share request identities.
        boot=read(save(root/'RUN-BOOT.json',dict(boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip())))['boot_id'] if not (root/'RUN-BOOT.json').exists() else read(pin(root/'RUN-BOOT.json'))['boot_id']
        def prepare_draw(d):
            index=d['draw_index']
            if draw_index is not None and index!=draw_index:return
            if lane is not None and assignments[index]!=lane:return
            directory=root/'groups'/str(d['draw_index']);directory.mkdir(parents=True,exist_ok=True)
            def publish_first_error(episode,episode_ref):
                from train_first_error import marker
                record=d['record']
                require(record['split']=='TRAIN' and not record['synthetic_fixture']
                        and episode['replicate']==0,'invalid first-error recording')
                save(marker(root,record['sample_id'],record['recording_ref_id']),dict(
                    schema='omni-first-error-v1',split='TRAIN',sample_id=record['sample_id'],
                    recording=record['recording_ref_id'],annotation=episode['annotation_sha256'],
                    run=plan['version'],policy=config['policy']['current_ref'],endpoint=c['endpoint_policy_ref'],
                    rule=early_rule,result=episode['first_error'],episode=episode_ref))
            def count_episode(episode):
                for item in episode['calls']:
                    node=item['packet']['stage'];limit=item['packet']['wire']['max_tokens']
                    row=outcomes.setdefault(node,dict(requests=0,length=0,max_observed_tokens=0,limit=limit))
                    require(row['limit']==limit,'different completion limits inside the same node window')
                    row['requests']+=1
                    row['length']+=item['reply']['finish_reason']=='length'
                    row['max_observed_tokens']=max(row['max_observed_tokens'],len(item['token_ids']))
            if (directory/'GENERATED.json').exists():
                if c.get('completion_tokens_by_node'):
                    for episode in read(pin(directory/'GENERATED.json'))['episodes']:
                        count_episode(episode)
                return
            origin=origins[d['record']['recording_ref_id']]
            if prepared_rows is None:
                annotation=selected_annotation(d,c,root,official_sources)
            else:
                annotation=prepared_rows[index]
                save(root/'annotations'/(digest(d['record']['recording_ref_id'])+'.json'),annotation)
            snapshot=clock['groups'][d['group_id']]['snapshot']
            if boundary_scope=='D':
                require(snapshot['rollout_scope']=='node' and snapshot['target_nodes']==['D'] and concurrency==1
                        and not (workflow_batch or batch_dispatch),
                        'D boundary needs the frozen single-decision lane')
            elif workflow_batch:
                require(snapshot['rollout_scope']=='system','workflow batching requires a system rollout')
            else:
                require((concurrency==1 and not batch_dispatch) or (snapshot['rollout_scope']=='node' and (snapshot['target_nodes']==['P'] or (snapshot['target_nodes'] in (['S1'],['S2']) and 'node_input_ref' in d['record']['online']))),
                        'concurrent capture requires one independent node request per episode')
            # One immutable screened wire for this draw. Materialize lazily:
            # a fully reconciled draw does not need its source packet again.
            screened_packet=None
            episodes={}
            def remember(k,episode):
                require(k not in episodes and episode['replicate']==k and
                        episode['episode_id']==d['group_id']+':e'+str(k),'episode belongs to another draw')
                if early_rule:
                    publish_first_error(episode,pin(directory/f'episode-{k}'/'GENERATED.json'))
                episodes[k]=episode
                if c.get('completion_tokens_by_node'):
                    count_episode(episode)
                if len(episodes)==replicates:
                    save(directory/'GENERATED.json',dict(group_id=d['group_id'],query_draw_id=d['query_draw_id'],
                        episodes=[episodes[i] for i in range(replicates)],policy=config['policy']))
            def prepare_episode(replicate):
                nonlocal screened_packet
                started=time.monotonic()
                ep=directory/('episode-'+str(replicate));ep.mkdir(exist_ok=True)
                eid=d['group_id']+':e'+str(replicate)
                identity=dict(run_id=plan['version'],attempt_id=eid,arm='fresh',protocol_hash=digest(profile),split_identity_hash=digest(config['screen_ref']))
                require(lease is not None,'original registry/fence required')
                cfg=base_transport
                if routes is not None:
                    name=assignments[index]
                    route=c['lane_transports'][name]
                    cfg=dict(base_transport,endpoint=route['local_endpoint'])
                    if name in sampling_activations:
                        cfg['sampling_activation'] = sampling_activations[name]
                    save(ep/'LANE.json',dict(lane=name,route=route,activation=runtime_evidence['lanes'][name]))
                transport=lease.transport(DirectHTTP(ep,dict(cfg,journal_identity=identity)))
                pending=[]
                terminal_context=None
                def transform(packet,parents):
                    seed=int(digest(dict(seed=c['seed'],draw=d['draw_index'],replicate=replicate,node=packet['stage'],branch=packet.get('branch')))[:15],16)
                    ident=dict(group_id=d['group_id'],episode_id=eid,node=packet['stage'],fold=packet['branch'] if packet['stage']=='S1' else None,
                        attempt_id=eid,replicate=replicate,seed=seed,parents=parents,run_id=plan['version'],boot_id=boot,query_id=d['record']['sample_id'],split='TRAIN')
                    if packet['stage']=='S2':ident['slot_type']=packet['branch']
                    selected_profile = d_profile if packet['stage'] == 'D' else profile
                    if packet['stage'] == 'D' and 'native_d_profile_ref' in c:
                        require(packet['wire'].get('response_format') is not None,
                                'D requires the native JSON response schema')
                    if boundary_scope=='D':
                        return boundary_d_wire(packet,terminal_context,c,protocol,ident)
                    return sample_packet(packet,selected_profile,ident,protocol,c.get('completion_tokens_by_node'))
                def admit(packet):
                    storage(root,c['runtime_storage_budget_bytes'])
                    if transport.inspect(packet)['state']=='absent':
                        require(lease is not None,'existing capture lease required');lease.check(packet,transport)
                def consume(packet,parse,reply):
                    activation = sampling_activations.get(assignments[index]) if routes is not None else None
                    value, item = observed_call(packet, reply, transport.inspect(packet)['response_bytes'],
                                                parse, wire_assets(packet,origin,ep), annotation, activation=activation,
                                                boundary=boundary_scope is not None)
                    packet_ref=save(ep/(packet['request_id']+'.packet.json'),packet)
                    if route_evidence:
                        item['native_packet_ref']=packet_ref
                    pending.append(item);return value,reply
                def close_episode():
                    require(all(transport.inspect(x['packet'])['state']=='observed' for x in pending),
                            'unresolved physical request cannot close episode')
                    result=dict(episode_id=eid,replicate=replicate,calls=pending,synthetic=False)
                    if boundary_scope is not None:
                        require(terminal_context is not None,'missing registered native decision input')
                        roots=['D'] if boundary_scope=='D' else ['P','S1']
                        if boundary_scope=='D':
                            call, = pending
                            require(call['packet']['wire_sha256']==terminal_context['sampled_wire'],
                                    'actual D wire differs from the prepared input')
                        context=boundary_context(terminal_context,
                            [p['original_packet'] for item in pending if (p:=item['packet'])['stage'] in roots])
                        require(digest(context)==boundary_inputs[d['record']['recording_ref_id']],
                                'observed boundary differs from the prepared input')
                        result['boundary_context'] = context
                        result['boundary'] = dict(scope=boundary_scope, condition=digest(context),
                            recording=d['record']['recording_ref_id'],sample_id=d['record']['sample_id'],
                            source_record_sha256=annotation['source_record_sha256'])
                    if early_rule:
                        result.update(annotation_sha256=annotation['source_record_sha256'],
                                      first_error=pipeline.first_error(final=True))
                    save(ep/'GENERATED.json',result)
                    return result
                def call(packet,parse):
                    admit(packet)
                    return consume(packet,parse,request_once(transport,packet))
                if clock['groups'][d['group_id']]['snapshot']['rollout_scope']=='node':
                    snap=clock['groups'][d['group_id']]['snapshot']
                    from rails import session_for,bind_branches,bind_selected_prepared
                    screened = 'node_input_ref' in d['record']['online']
                    if screened:
                        from material import node_screen_packet
                        if screened_packet is None:
                            screened_packet=node_screen_packet(d,snap,annotation,origin)
                        candidates=[screened_packet]
                        node=screened_packet['stage']
                        if node not in screened_parsers:
                            if node=='P':
                                from rails import node_p_parser
                                screened_parsers[node]=node_p_parser(c)
                            elif node in ('S1','S2'):
                                from s1_reply_parser import make_parser
                                screened_parsers[node]=make_parser(c['screened_s1_parser_refs'],node=node)
                            else:raise ValueError('unsupported screened node')
                    else:
                        session=session_for(Session,c,ep,identity)
                        candidates=selected_material(d) if boundary_scope!='D' else []
                        if boundary_scope!='D':
                            bind_selected_prepared(session,d)
                            sample=selected_sample(d,session)
                            session.prepare(sample)
                    from material import hydrate_packets
                    # Node training consumes only its frozen target packets.
                    # Hydrating every historical S2/D packet first introduced
                    # unrelated parsers, source reconstruction and failure gates.
                    targets=[p for p in candidates if p['stage'] in snap['target_nodes']]
                    targets=diagnostic_targets(config,targets)
                    if config.get('diagnostic_packet_selection'):
                        save(ep/'DIAGNOSTIC-TARGETS.json',dict(
                            selection=config['diagnostic_packet_selection'],
                            available=len(candidates),selected=[dict(node=p['stage'],
                            request_id=p['request_id'],wire_sha256=p['wire_sha256']) for p in targets],
                            outcome_used=False,trainable=False))
                    d_runtimes={}
                    if boundary_scope=='D':
                        require(not screened, 'D boundary requires its original frozen upstream')
                        targets,d_runtimes,terminal_context=prepare_boundary_d(session,d)
                        target, = targets
                        terminal_context['sampled_wire']=transform(target,[])['wire_sha256']
                        require(digest(boundary_context(terminal_context,targets))==
                                boundary_inputs[d['record']['recording_ref_id']], 'prepared D input changed')
                    elif 'node_input_ref' not in d['record']['online']:
                        targets=hydrate_packets(session,d,targets,d_runtimes=d_runtimes)
                    require(targets and set(p['stage'] for p in targets)==set(snap['target_nodes']),'selected frozen target packets missing')
                    for packet in targets:
                        parents=[packet['frozen_s1_request_id']] if screened and packet['stage']=='S2' else []
                        p=transform(packet,parents)
                        if screened:
                            parser=screened_parsers[p['stage']]
                        elif p['stage']=='P':
                            from rails import bind_p
                            bind_p(session.collector(p['sample_id']).adapter)
                            parser=lambda q,r:session.collector(q['sample_id']).adapter.parse_p(q,r)
                        elif p['stage'] in ('S1','S2'):parser=lambda q,r:session.collector(q['sample_id']).adapter.parse_branches(q['stage'],[q],[r])[0]
                        else:
                            # Retained D packet contains exact original runtime
                            # source/config; factory consumes its current source.
                            # Hydration already verified and reconstructed this
                            # exact runtime. Consume it once within this episode;
                            # do not repeat knowledge/source restoration.
                            runtime,packet=d_runtimes.pop(packet['request_id'])
                            original_request=runtime.request
                            runtime.request=lambda inner:transform(original_request(inner),[])
                            session.runtime[p['sample_id']]=runtime
                            parser=lambda q,r:session.parse_d([q],[r])
                        if concurrency>1 or batch_dispatch:
                            require(len(targets)==1 and (p['stage']=='P' or (screened and p['stage'] in ('S1','S2'))),'expected one independent wire')
                            admit(p)
                            supply=ep/'SUPPLY.json'
                            if not supply.exists():
                                save(supply,dict(prepare_and_admit_seconds=time.monotonic()-started))
                            def finish(reply):
                                consume(p,parser,reply)
                                return close_episode()
                            return transport,p,finish
                        call(p,parser)
                else:
                    from rails import bind_branches
                    session,sample,prepared,event=prepare_system_roots(config,d,annotation,ep,identity)
                    if boundary_scope=='system':
                        terminal_context=boundary_system_context(sample,prepared,event)
                        roots=session.p(prepared,event)+session.s1(prepared)
                        require(digest(boundary_context(terminal_context,roots))==
                                boundary_inputs[d['record']['recording_ref_id']], 'prepared system input changed')
                    stages=dict(prepare=dict(output=dict(prepared=prepared)))
                    # Current per-episode journal identity is consumed by the
                    # original closure verifier for all node receipts.
                    session.collection.cfg=copy.deepcopy(session.collection.cfg)
                    for stage in ('P','S1','S2','D'):session.collection.cfg['stages'][stage]['journal_identity']=identity
                    actual_adapter=session.collector(sample['sample_id']).adapter
                    from rails import bind_p
                    bind_p(actual_adapter)
                    bind_branches(actual_adapter,transform)
                    if boundary_scope=='system':
                        ps=[transform(p,[]) for p in roots if p['stage']=='P']
                        s1_roots=[transform(p,[]) for p in roots if p['stage']=='S1']
                    else:
                        ps=[transform(p,[]) for p in session.p(prepared,event)]
                        s1_roots=None
                    def seal_parents(packets):
                        seal_native_parents(ep,session,d,prepared,packets,pending,
                            profile_ref=c['profile_ref'],protocol_ref=protocol_ref)
                    sink=seal_parents if route_evidence else None
                    if sdk:
                        pipeline = SystemStages(session,sample,prepared,stages,ps,transform,
                                                parent_sink=sink,s1_roots=s1_roots)
                        if early_rule:
                            from train_first_error import judge,outcome
                            def classify(call):
                                node=call['packet']['stage']
                                return judge(node,call['online'],call['output'],
                                             labels_for(node,call['online'],annotation),early_rule)
                            pipeline.first_error=lambda final=False:outcome(
                                pending,classify,reached_d=not final or any(x['packet']['stage']=='D' for x in pending))
                        return sample['sample_id'],pipeline,admit,consume,transport,close_episode
                    if workflow_batch:
                        def workflow():
                            steps = system_stages(session, sample, prepared, stages, ps, transform,
                                                  concurrent_roots=True, parent_sink=sink)
                            replies = None
                            while True:
                                try:
                                    stage = steps.send(replies)
                                except StopIteration:
                                    return close_episode()
                                requests = []
                                for packet, parser in stage:
                                    admit(packet)
                                    def finish(reply, packet=packet, parser=parser):
                                        return consume(packet, parser, reply)[1]
                                    requests.append((transport, packet, finish))
                                replies = yield requests
                        return workflow()
                    execute_system(session,sample,prepared,stages,ps,call,transform,parent_sink=sink)
                return close_episode()
            for replicate in range(replicates):
                saved=directory/f'episode-{replicate}'/'GENERATED.json'
                if saved.exists():
                    remember(replicate,read(pin(saved)))
                elif concurrency==1 and not batch_dispatch and not workflow_batch:
                    remember(replicate,prepare_episode(replicate))
                else:
                    work = prepare_episode(replicate)
                    store = lambda episode,k=replicate:remember(k,episode)
                    yield (*work,store) if sdk else (work,store)
        if sdk:
            workflows = (work for draw in plan['draws'] for work in prepare_draw(draw))
            metrics = dispatch_native_workflows(workflows, concurrency, sdk, demand=c.get('train_demand'))
        elif workflow_batch:
            workflows = (work for draw in plan['draws'] for work in prepare_draw(draw))
            metrics = dispatch_workflows(workflows, concurrency)
        else:
            metrics = dispatch_draws(plan['draws'],prepare_draw,concurrency,unit,prepare_ahead=prepare_ahead)
        if config.get('finite_capture') and metrics is not None:
            save(root.parent/'lease'/lane/'timing'/f'{time.time_ns()}.json',
                 dict(metrics,lane=lane,run=plan['version'],completion=outcomes))
    if draw_index is None and lane is None:
        close_generation(root,plan)


def close_generation(root,plan):
    for d in plan['draws']:
        group=read(pin(root/'groups'/str(d['draw_index'])/'GENERATED.json'))
        require(group['group_id']==d['group_id'],'wrong group completion')
    save(root/'GENERATION-CLOSED.json',dict(selected_cohort_ref=pin(root/'SELECTED.json'),groups=plan['group_ids'],training_ready=False,
        next='original NativeOmniWorker current/reference same-action capture -> consumer -> configured_update',automatic_next_cohort=False))


def execute_system(session,sample,prepared,stages,ps,call,transform,*,parent_sink=None):
    """Original independent P/S1 roots, S1->S2, original terminal D route."""
    steps = system_stages(session, sample, prepared, stages, ps, transform, parent_sink=parent_sink)
    replies = None
    while True:
        try:
            stage = steps.send(replies)
        except StopIteration as done:
            return done.value
        replies = [call(packet, parse)[1] for packet, parse in stage]


class SystemStages:
    """Shared production stage semantics for legacy and SDK capture."""

    def __init__(self, session, sample, prepared, stages, ps, transform, *, parent_sink=None,
                 s1_roots=None):
        self.session = session
        self.sample = sample
        self.prepared = prepared
        self.stages = stages
        self.ps = ps
        self.transform = transform
        self.parent_sink = parent_sink
        self.s1_roots = s1_roots
        self.terminal = None

    def calls(self, node):
        session = self.session
        require(all(parent in self.stages for parent in dict(SYSTEM_DAG)[node]), 'stage has unfinished parents')
        if node=='P':
            return [(p,lambda q,r:session.parse_p([q],[r])) for p in self.ps]
        if node in ('S1','S2'):
            if node=='S1':
                packets = session.s1(self.prepared) if self.s1_roots is None else self.s1_roots
            else:
                s1 = self.stages['S1']
                packets = session.s2(self.prepared,s1['transport_replies'],s1['transport_packets'])
            return [(p,lambda q,r:session.parse_s(node,[q],[r])[0]) for p in packets]

        sid = self.sample['sample_id']
        stages = self.stages
        parents = {n:stages[n]['transport_packets'] for n in ('P','S1','S2')}
        # The original closure must verify the actual sampled wire from each branch.
        session.prepared[sid].update(P=parents['P'][0], S1=parents['S1'])
        observed = {n:{p['request_id']:r['native_envelope'] for p,r in
                      zip(packets,stages[n]['transport_replies'],strict=True)}
                    for n,packets in parents.items()}
        self.terminal = session.collector(sid).advance(session.prepared[sid],observed)['terminal_contract']
        if not self.terminal['upstream_ready']:
            return []
        if self.parent_sink is not None:
            self.parent_sink(parents)
        source = session.close_source(self.sample,stages)
        packets = session.d(self.sample,source)
        runtime = session.runtime[sid]
        old_request = runtime.request
        parent_ids = [p['request_id'] for group in parents.values() for p in group]
        runtime.request = lambda packet:self.transform(old_request(packet),parent_ids)
        return [(self.transform(p,parent_ids),lambda q,r:session.parse_d([q],[r])) for p in packets]

    def accept(self, node, packets, replies):
        require(node not in self.stages and len(packets)==len(replies), 'stage receipt differs')
        self.stages[node] = dict(status='done',transport_packets=packets,transport_replies=replies)
        if node=='S1' and self.parent_sink is not None:
            self.parent_sink(dict(S1=packets))


def system_stages(session, sample, prepared, stages, ps, transform, *, concurrent_roots=False, parent_sink=None):
    """Legacy batching uses the same stage builders and terminal contract."""
    pipeline = SystemStages(session,sample,prepared,stages,ps,transform,parent_sink=parent_sink)
    p_calls = pipeline.calls('P')
    if concurrent_roots:
        s1 = pipeline.calls('S1')
        roots = yield p_calls + s1
        pipeline.accept('P',ps,roots[:len(ps)])
        pipeline.accept('S1',[p for p,_ in s1],roots[len(ps):])
    else:
        pipeline.accept('P',ps,(yield p_calls))
        s1 = pipeline.calls('S1')
        pipeline.accept('S1',[p for p,_ in s1],(yield s1))
    s2 = pipeline.calls('S2')
    pipeline.accept('S2',[p for p,_ in s2],(yield s2))
    decision = pipeline.calls('D')
    if decision:
        pipeline.accept('D',[p for p,_ in decision],(yield decision))
    return pipeline.terminal


def finalize_on_worker(worker,adapted,native_config,root,rank,*,directory=None,
                       resident=False,cost_receipt=None,accepted_sink=None):
    """Current/reference fixed-action forwards on the ORIGINAL resident worker.

    Uses original inputs_for and forward. No worker, optimizer or trainer copy.
    Reference is explicitly the independent frozen base, never current alias.
    """
    import torch
    import torch.distributed as dist
    if not resident:
        from native_update import configure_imports
        configure_imports()
    from validate_npu import inputs_for
    from forward import forward
    from cohort import publish
    pending=read(native_config['pending_capture_ref']);config=read(pending['input_ref'])
    if native_config.get('local_official_source_ref'):
        config['capture']['official_source_config_ref']=native_config['local_official_source_ref']
    directory=Path(directory if directory is not None else pending['cohort_root'])
    plan=read(pin(directory/'SELECTED.json'))
    require(native_config['enabled'] is True,'explicit real capture/training enabled required')
    require((directory/'GENERATION-CLOSED.json').is_file(),'full selected generation not closed')
    learning=read(config['learning_config_ref']);clock=read(pin(directory/'RESERVED-CLOCK.json'))
    from policy import validate
    current,reference=validate(config['policy'],learning,clock)
    if current['kind']=='checkpoint' and not resident:
        # Restore native optimizer/current weights once BEFORE any current-policy
        # score. Original configured_update restores again for audited update.
        from training_state import restore_checkpoint
        from task_runtime import task_module
        prior_learning=read(native_config['restore_learning_config_ref'])
        prior_consumer=read(native_config['restore_consumer_config_ref'])
        restore_checkpoint(worker,native_config['restore_checkpoint_ref'],lambda s:task_module().create_clock(prior_learning,s,consumer_config=prior_consumer))
    consumer_ref=native_config.get('local_consumer_ref') or pin(directory/'CONSUMER.json')
    consumer_config=read(consumer_ref)
    mapping=read(consumer_config['recording_map_ref']);origins={r['recording_ref_id']:r for r in mapping['records']}
    processor=worker.processor;tokenizer=worker.tokenizer
    model_path=Path(native_config['model_path']);assets=[pin(model_path/n) for n in ('tokenizer.json','tokenizer_config.json') if (model_path/n).exists()]
    if rank==0:
        save(directory/'TOKENIZER.json',dict(schema='retained-tokenizer-v1',assets=assets,vocab_size=len(tokenizer),pad_token_id=tokenizer.pad_token_id))
        save(directory/'PROCESSOR.json',dict(schema='retained-audio-processor-v1',assets=assets+[pin(model_path/'preprocessor_config.json')],feature_layout='audio_feature_time',feature_bins=128,
            position_layout='retained_multi_axis',position_axes=['rope_axis','tokens'],position_non_token_shape=[3],audio_pad_token_id=tokenizer.convert_tokens_to_ids('<|audio_pad|>')))
    dist.barrier()
    version=learning['kernel']['behavior_policy_vector'];device=next(worker.actor.actor_module.parameters()).device
    from reference_scores import cached_reference,commit_reference
    def broadcast_cache(value):
        objects=[value];dist.broadcast_object_list(objects,src=0);return objects[0]
    parity_first=None
    if 'prepared_cache_bytes' in config['capture']:
        budget=config['capture']['prepared_cache_bytes']
        require(native_config.get('prepared_cache_bytes',budget)==budget,'native cache differs from experiment')
    else:
        budget=native_config.get('prepared_cache_bytes',64*1024*1024)  # legacy snapshot
    prepared_cache=PreparedPacketCache(processor,budget)
    batched_reference=None
    if native_config.get('reference_batch'):
        from reference_batch import frozen_reference_window
        # A resumed window retains committed GROUPs. Only score uncommitted groups.
        def pending_generated():
            for draw in plan['draws']:
                folder=directory/'groups'/str(draw['draw_index'])
                if not (folder/'GROUP.json').exists():
                    generated=read(pin(folder/'GENERATED.json'))
                    require(generated['policy']==config['policy'],'reference batch mixed policy')
                    yield generated
        batched_reference,batch_stats=frozen_reference_window(worker,adapted,pending_generated(),
            prepared_cache,inputs_for,native_config['reference_batch'],cache_root=directory,
            namespace=dict(reference=config['policy']['reference_ref'],processor=pin(directory/'PROCESSOR.json'),
                native_config=digest(native_config),input_ref=pending['input_ref']))
        if rank==0:
            save(directory/('REFERENCE-BATCH-'+digest([sorted(batched_reference),batch_stats])+'.json'),batch_stats)
    sharded = native_config.get('group_preparation') == 'shard_by_draw_v1'
    if sharded:
        require(resident and accepted_sink is not None and batched_reference is not None,
                'group sharding requires completed collective reference scores')
    processor_ref = pin(directory/'PROCESSOR.json')
    tokenizer_ref = pin(directory/'TOKENIZER.json')

    def assemble_group(d):
        nonlocal parity_first
        storage(directory,config['capture']['runtime_storage_budget_bytes'])
        gd=directory/'groups'/str(d['draw_index'])
        if (gd/'GROUP.json').exists():return
        generated=read(pin(gd/'GENERATED.json'))
        static_fields = {}
        origin=origins[d['record']['recording_ref_id']];episodes=[];supervision={};costs=[];frozen={}
        snapshot=clock['groups'][d['group_id']]['snapshot']
        # One restored actor in eval mode, one recording group, no optimizer step.
        group_scores={} if native_config.get('reuse_group_current_scores',False) else None
        for ge in generated['episodes']:
            calls=[];off={};idmap={x['packet']['request_id']:ge['episode_id']+':c'+str(i) for i,x in enumerate(ge['calls'])}
            for ci,item in enumerate(ge['calls']):
                packet=item['packet'];node=packet['stage'];tokens=item['token_ids'];online=item['online'];output=item['output']
                cache_hits_before=prepared_cache.hits
                prepared=prepared_cache.prepare(packet)
                prepared_cache_hit=prepared_cache.hits>cache_hits_before
                require(item['prompt_token_ids']==prepared['encoded']['input_ids'][0].tolist(),'actual HTTP/HF prompt tokens differ; preserve capture, no refill')
                inputs=inputs_for(prepared,tokens,adapted,device)
                if batched_reference is not None:
                    # The legacy scalar CPU reducer requires the pre-update policy
                    # probabilities. Same-version rollout observed these directly.
                    # Native GRPO's differentiable current scores come from actor.forward.
                    require(config['policy'].get('formal_sampled') and generated['policy']==config['policy']
                            and current['step']==clock['successful_optimizer_steps'],
                            'sampled pre-update policy does not match this window')
                    cur=item['behavior_logprobs']
                    refp,reference_entry=batched_reference[packet['request_id']]
                    reused_current=True
                else:
                    was_training=worker.actor.actor_module.training;worker.actor.actor_module.eval()
                    try:
                        score_key=None
                        if group_scores is not None:
                            score_key=(prepared_cache.conditioning_key(packet),node,
                                       tuple(item['prompt_token_ids']),tuple(tokens))
                        reused_current=group_scores is not None and score_key in group_scores
                        with torch.no_grad():
                            if reused_current:
                                cur=group_scores[score_key]
                            elif tokens:
                                _,cur=forward(worker.actor,inputs,temperature=1.,feature_dtype=torch.bfloat16)
                                cur=cur[0].detach().float().cpu().tolist()
                            else:cur=[]
                            handle=getattr(worker.actor.actor_module,'_handle',None)
                            if handle is not None:handle.reshard(True)
                        def compute_reference():
                            with torch.no_grad(),adapted.disable_adapter():
                                if tokens:
                                    _,value=forward(worker.actor,inputs,temperature=1.,feature_dtype=torch.bfloat16)
                                    value=value[0].detach().float().cpu().tolist()
                                else:value=[]
                                handle=getattr(worker.actor.actor_module,'_handle',None)
                                if handle is not None:handle.reshard(True)
                                return value
                        refp,reference_entry=cached_reference(directory,dict(
                            input_ref=pending['input_ref'],reference_ref=config['policy']['reference_ref'],
                            native_config=digest(native_config),request_id=packet['request_id'],
                            conditioning_sha256=digest(packet['wire']['messages']),
                            prompt_token_ids=item['prompt_token_ids'],action_token_ids=tokens,
                            processor_ref=pin(directory/'PROCESSOR.json')),len(tokens),compute_reference,
                            rank=rank,broadcast=broadcast_cache)
                    finally:worker.actor.actor_module.train(was_training)
                    peers=[None]*dist.get_world_size();dist.all_gather_object(peers,dict(current=cur,reference=refp))
                    require(all(p==peers[0] for p in peers),'same-action rank capture differs')
                    if group_scores is not None and tokens and not reused_current:
                        group_scores[score_key]=cur
                    commit_reference(reference_entry,refp,rank=rank,broadcast=broadcast_cache)
                    old=torch.tensor(item['behavior_logprobs']);now=torch.tensor(cur)
                    tolerance=native_config['parity']
                    compare_behavior(directory,packet,item,old,now,tolerance,rank)
                    if current['kind']=='base':require(cur==refp,'initial base vs zero-init adapter identity failed')
                enc=prepared['encoded'];prompt=enc['input_ids'][0].tolist();pos=inputs['position_ids'][0].cpu().tolist()
                # Only inputs_for's action-dependent positions are rebuilt per reply.
                # Scope to this draw, keyed by the full processor input including audio.
                key_static = prepared_cache.conditioning_key(packet) if sharded else None
                if not sharded or key_static not in static_fields:
                    audio = dict(audio_features=enc['input_features'].tolist(),
                                 feature_mask=enc['feature_attention_mask'].long().tolist(),
                                 effective_audio_lengths=enc['feature_attention_mask'].sum(-1).tolist())
                    if sharded:static_fields[key_static] = audio
                else:
                    audio = static_fields[key_static]
                f=dict(prompt_token_ids=prompt,action_token_ids=tokens,behavior_logprobs=item['behavior_logprobs'],action_mask=[1]*len(tokens),
                    behavior_policy_version=version[node],adapter_vector=version,probability_semantics='same_effective_behavior_distribution_and_action_history',
                    sampling_distribution=consumer_config['sampling_distribution'],processor_manifest=processor_ref,tokenizer_manifest=tokenizer_ref,**audio,
                    attention_mask=[1]*(len(prompt)+len(tokens)),position_ids=pos,modality_assets=online['audio_assets'],recording_id=origin['capture_recording_id'],
                    audio_token_lengths=audio_spans(prompt,tokenizer.convert_tokens_to_ids('<|audio_pad|>')),prompt_messages=packet['wire']['messages'],prompt_text=prepared['prompt'],
                    action_text=item['raw_output'],decoded_action_text=tokenizer.decode(tokens,skip_special_tokens=True,clean_up_tokenization_spaces=False),
                    input_boundary='online_only_no_reference',capture_origin='runtime_capture')
                # Retain exact decode: any EOS/text policy mismatch stops admission.
                require(f['action_text']==f['decoded_action_text'],'decoded sampled token text differs')
                f['captured_tensor_schema']=dict(processor_manifest_sha256=digest(f['processor_manifest']),consumer_contract_version='unified-omni-retained-padded-v1',
                    tensors={k:dict(shape=list(torch.tensor(f[k]).shape),axes=a) for k,a in dict(audio_features=['audio','feature','time'],feature_mask=['audio','time'],position_ids=['rope_axis','tokens'],effective_audio_lengths=['audio']).items()})
                f['capture_binding']=dict(online_input_sha256=digest(online),output_sha256=digest(output),fields_sha256=digest(f))
                identity=packet['fresh_capture_identity'];request_identity={k:identity[k] for k in ('boot_id','run_id','attempt_id')};request_identity['request_id']=packet['request_id']
                cid=idmap[packet['request_id']];key=node+(':'+str(packet['branch']) if node in ('S1','S2') else '')
                external=packet.get('frozen_s1_request_id') if node=='S2' and snapshot['rollout_scope']=='node' else None
                if external:
                    require(identity['parents']==[external] and external not in idmap and snapshot['frozen_upstream_release'],
                            'isolated S2 branch requires exactly its frozen S1 parent')
                call=dict(call_id=cid,node=node,input_key=key,parents=[] if external else [idmap[p] for p in identity['parents']],request_identity=request_identity,
                    observed_terminal=True,online_gold_injected=False,online_input=online,output=output,behavior_policy_version=version[node],adapter_vector=version,
                    probability_semantics=f['probability_semantics'],token_ids=tokens,token_kinds=['generated_eos' if t==tokenizer.eos_token_id else 'generated_action' for t in tokens],
                    action_mask=[1]*len(tokens),old_logprobs=item['behavior_logprobs'],current_logprobs=cur,reference_logprobs=refp,training_fields=f,raw_output=item['raw_output'])
                if external:
                    call['frozen_upstream_parent']=dict(request_id=external,release=snapshot['frozen_upstream_release'])
                if batched_reference is not None:
                    call['preupdate_logprob_source']='observed_actor_rollout_same_policy'
                if not tokens:call['zero_action_terminal_observed']=True
                # Offline source facts stay in the separated supervision file.
                call['receipt']=dict(request_identity=request_identity,episode_id=ge['episode_id'],call_id=cid,payload_sha256=digest(call))
                calls.append(call)
                if key in frozen:require(frozen[key]==online or snapshot['rollout_scope']=='system','node inputs changed inside group')
                else:frozen[key]=online
                part=dict(online=online,output=output,labels=labels_for(node,online,item['annotation']),call_ids=[cid])
                component='system' if node=='D' and snapshot['rollout_scope']=='system' else node
                off.setdefault(component,dict(calls=[]))['calls'].append(part)
                if component=='system':off.setdefault('D',dict(calls=[]))['calls'].append(copy.deepcopy(part))
                costs.append(dict(request_id=packet['request_id'],usage=item['usage'],journal=item['envelope'],current_forward_tokens=len(prompt)+len(tokens) if tokens and not reused_current else 0,
                    reference_forward_tokens=len(prompt)+len(tokens) if tokens and not reference_entry['hit'] else 0,
                    reference_cache_hit=reference_entry['hit'],
                    reference_score_source_request_id=reference_entry['source_request_id'],
                    prepared_input_cache_hit=prepared_cache_hit,
                    currency_cost=None,npu_seconds=None))
                if group_scores is not None:
                    costs[-1]['current_score_cache_hit']=reused_current
                if batched_reference is None and parity_first is None and snapshot['trainable_mask'][node] and tokens:
                    parity_first=(prepared,item,pos,dict(group_id=d['group_id'],episode_id=ge['episode_id'],call_id=cid,node=node))
            terminal='valid_final' if all(c['output']['terminal']=='valid_final' for c in calls) else next(c['output']['terminal'] for c in calls if c['output']['terminal']!='valid_final')
            ep=dict(episode_id=ge['episode_id'],replicate=ge['replicate'],query_draw_id=d['query_draw_id'],query_id=d['record']['sample_id'],recording_id=origin['capture_recording_id'],sampling_round=plan['version'],
                terminal=terminal,physical_requests_drained=True,rollout_scope=snapshot['rollout_scope'],request_roster=[c['request_identity'] for c in calls],expected_call_keys=[c['input_key'] for c in calls],calls=calls)
            if snapshot['rollout_scope']=='system':ep.update(system_episode_closed=True,s2_requested_input_keys=[c['input_key'] for c in calls if c['node']=='S2'],early_termination_accounted=True,joint_labels_observable=labels_for('D',{},ge['calls'][0]['annotation']) is not None)
            episodes.append(ep);supervision[ge['episode_id']]=off
        group=dict(group_id=d['group_id'],query_draw_id=d['query_draw_id'],query_id=d['record']['sample_id'],recording_id=origin['capture_recording_id'],sampling_round=plan['version'],split='TRAIN',
            gold_in_actual_pre_P_dynamic_retrieval=True,fresh_on_policy=True,closed=True,system_version=learning['system_version'],baseline=learning['kernel']['baseline'],behavior_policy_vector=version,
            group_size=learning['kernel']['G'],snapshot=snapshot,frozen_upstream_release=snapshot['frozen_upstream_release'],frozen_inputs=frozen if snapshot['rollout_scope']=='node' else {},episodes=episodes,
            closure=dict(group_id=d['group_id'],episode_ids=[e['episode_id'] for e in episodes],snapshot_sha256=snapshot['snapshot_sha256']))
        result=dict(group_id=d['group_id'],query_draw_id=d['query_draw_id'],policy=config['policy'],synthetic=False,costs=costs,
            task_records=[dict(group_id=d['group_id'],episode_id=ge['episode_id'],call_id=ge['episode_id']+':c'+str(i),node=item['packet']['stage'],annotation=item['annotation'],packet=item['packet']['original_packet']) for ge in generated['episodes'] for i,item in enumerate(ge['calls'])],
            online=dict(online=dict(audio_assets=[origin['audio_ref']]),behavior_bundle=dict(schema='unified-behavior-bundle-v1',synthetic=False,online_gold_injected=False,global_query_count=1,groups=[group])),
            offline=dict(supervision=d['record']['offline_supervision'],group_supervision=supervision))
        if sharded:
            from cohort import group_storage
            save(gd/'GROUP.json', group_storage(result))
        elif rank == 0:
            save(gd/'GROUP.json',result)

    if sharded:
        from resident import collectively
        def assemble_owned():
            for draw in plan['draws'][rank::dist.get_world_size()]:
                assemble_group(draw)
        collectively(assemble_owned)
    else:
        for draw in plan['draws']:
            assemble_group(draw)
            dist.barrier()
    parity_first=None
    if batched_reference is None and parity_first is None:
        # Recover first trainable row from durable captured groups; do not sample
        # or repeat actor/reference forwards when GROUP is already committed.
        for d in plan['draws']:
            data=read(pin(directory/'groups'/str(d['draw_index'])/'GENERATED.json'))
            for ge in data['episodes']:
                for ci,item in enumerate(ge['calls']):
                    node=item['packet']['stage']
                    if clock['groups'][d['group_id']]['snapshot']['trainable_mask'][node] and item['token_ids']:
                        prepared=prepared_cache.prepare(item['packet'])
                        retained=read(pin(directory/'groups'/str(d['draw_index'])/'GROUP.json'))
                        call=retained['online']['behavior_bundle']['groups'][0]['episodes'][ge['replicate']]['calls'][ci]
                        parity_first=(prepared,item,call['training_fields']['position_ids'],{})
                        break
                if parity_first:break
            if parity_first:break
    def close_on_publisher():
        nonlocal config
        if rank!=0:return
        # Reuse actual first actor row for original checkpoint->rollout parity.
        # Generated from real capture, never user-supplied future hashes.
        if parity_first:
            prepared,item,positions,ident=parity_first
            target=directory/'PARITY';target.mkdir(exist_ok=True)
            from native_artifacts import save_torch
            if not (target/'prepared.pt').exists():save_torch(target/'prepared.pt',prepared)
            save(target/'capture.json',dict(records=[dict(prompt_token_ids=item['prompt_token_ids'],token_ids=item['token_ids'])]))
            save(target/'positions.json',dict(positions=positions))
            config=copy.deepcopy(config);config['native'].update(parity_input_refs={k:pin(target/name) for k,name in dict(prepared='prepared.pt',capture='capture.json',positions='positions.json').items()},parity_record_index=0)
        release=publish(config,directory,**({'row_encoding':native_config['row_encoding']} if 'row_encoding' in native_config else {}),**({'accepted_sink':accepted_sink} if accepted_sink else {}),**({'consumer_ref':consumer_ref} if native_config.get('local_consumer_ref') else {}))
        generated_native=read(release['native_config_ref']);generated_native['enabled']=True
        from execution import cost_plan
        generated_native.update(cost_receipt if cost_receipt is not None else cost_plan(config,directory,worker.tokenizer))
        generated_native.pop('pending_capture_ref',None)
        save(directory/'NATIVE.accepted.json',generated_native)
    if hasattr(accepted_sink,'overlap'):
        require(sharded and parity_first is None and batched_reference is not None,'unsupported overlapped publication')
        accepted_sink.overlap(directory,config,consumer_config,plan,clock,learning,origins,labels_for,
                              cost_receipt,consumer_ref,native_config.get('row_encoding','original'))
    elif accepted_sink is not None:
        from resident import collectively
        collectively(close_on_publisher)
    else:
        close_on_publisher()
        dist.barrier()
    return read(pin(directory/'NATIVE.accepted.json'))


def compare_behavior(directory,packet,item,old,now,tolerance,rank):
    require(old.shape==now.shape,'behavior/current action count differs')
    delta=old-now
    passed=bool((delta.abs()<=tolerance['token_atol']+
        tolerance['token_rtol']*old.abs()).all()) and abs(float(delta.sum()))<=tolerance['sequence_atol']
    if not passed and rank==0:
        absolute=delta.abs()
        save(directory/'BEHAVIOR-PARITY-FAILED.json',dict(request_id=packet['request_id'],
            node=packet['stage'],prompt_tokens=len(item['prompt_token_ids']),
            action_tokens=len(item['token_ids']),thresholds=tolerance,
            max_token_abs=float(absolute.max()) if absolute.numel() else 0.0,
            max_token_index=int(absolute.argmax()) if absolute.numel() else None,
            sequence_abs=abs(float(delta.sum()))))
    require(passed,'behavior/current parity failed; no training')


def audio_spans(tokens,audio_id):
    lengths=[];previous=-2
    for i,t in enumerate(tokens):
        if t==audio_id:
            if i!=previous+1:lengths.append(0)
            lengths[-1]+=1;previous=i
    return lengths


class PreparedPacketCache:
    """Bounded worker-local CPU cache; no model outputs or action state.

    The processor is fixed for this instance. Conditioning includes audio,
    message order and every option read by prepare_packet/render_prompt. Decode
    seed and limits do not affect preprocessing and vary between replicas.
    Copies protect against consumers that
    mutate tensors while constructing action-dependent training inputs.
    """
    def __init__(self,processor,max_bytes=64*1024*1024):
        from collections import OrderedDict
        require(type(max_bytes) is int and max_bytes>=0,'prepared cache byte budget')
        self.processor=processor;self.max_bytes=max_bytes;self.entries=OrderedDict()
        self.bytes=0;self.hits=0;self.misses=0

    @staticmethod
    def size(value):
        import sys
        if hasattr(value,'numel') and hasattr(value,'element_size'):
            return value.numel()*value.element_size()+sys.getsizeof(value)
        if hasattr(value,'nbytes'):return int(value.nbytes)+sys.getsizeof(value)
        if isinstance(value,dict):return sys.getsizeof(value)+sum(PreparedPacketCache.size(k)+PreparedPacketCache.size(v) for k,v in value.items())
        if isinstance(value,(list,tuple)):return sys.getsizeof(value)+sum(PreparedPacketCache.size(v) for v in value)
        return sys.getsizeof(value)

    @staticmethod
    def conditioning_key(packet):
        wire=packet['wire']
        return digest(dict(messages=wire['messages'],
            chat_template_kwargs=wire.get('chat_template_kwargs',{}),
            add_generation_prompt=wire.get('add_generation_prompt',True),
            continue_final_message=wire.get('continue_final_message',False)))

    def prepare(self,packet):
        key=self.conditioning_key(packet)
        if key in self.entries:
            self.hits+=1;self.entries.move_to_end(key)
            return copy.deepcopy(self.entries[key][0])
        self.misses+=1
        value=prepare_packet(self.processor,packet);size=self.size(value)+self.size(key)+128
        if size<=self.max_bytes:
            while self.entries and self.bytes+size>self.max_bytes:
                _,(_,old_size)=self.entries.popitem(last=False);self.bytes-=old_size
            self.entries[key]=(copy.deepcopy(value),size);self.bytes+=size
        return value


def prepare_packet(processor,packet,*,renderer=None):
    """Same processor/waveform boundary as original prepare_cpu, no model load."""
    import io
    import numpy as np
    import soundfile as sf
    messages=copy.deepcopy(packet['wire']['messages']);waves=[]
    for m in messages:
        if isinstance(m['content'],list):
            for i,item in enumerate(m['content']):
                if item['type']=='input_audio':
                    wave,rate=sf.read(io.BytesIO(base64.b64decode(item['input_audio']['data'])),dtype='float32')
                    require(rate==16000 and wave.ndim==1,'original mono16k wire required')
                    wave=np.pad(wave,(0,(-len(wave))%160));waves.append(wave);m['content'][i]=dict(type='audio',audio=wave)
    require(waves,'original audio required')
    if renderer is None:
        renderer=load(BASE/'rollout-capture-contract/capture.py','actor_prompt_contract').render_prompt
    prompt=renderer(processor,messages,packet['wire'])
    enc=processor(text=[prompt],audio=waves,sampling_rate=16000,return_tensors='pt',padding=True,truncation=False)
    return dict(encoded=dict(enc),waves=waves,prompt=prompt)


def selected_annotation(draw,capture_config,root,official_sources=None):
    from official import annotation,sources
    if official_sources is None:
        with sources(dict(capture=capture_config)) as (bound,_):return selected_annotation(draw,capture_config,root,bound)
    result=annotation(draw,official_sources)
    save(Path(root)/'annotations'/(digest(draw['record']['recording_ref_id'])+'.json'),result)
    return result


def selected_sample(draw,session):
    proof=session.proof(draw['record']['recording_ref_id'])
    require(proof['sample_id']==draw['record']['sample_id'] and proof['source_id']==draw['record']['source_id'],'selected source proof mismatch')
    return dict(sample_id=proof['sample_id'],reference_id=proof['reference_id'],source_id=proof['source_id'],domain=proof['domain'],split='TRAIN',recording_file=proof['recording_file'],source_record_sha256=proof['source_record_sha256'])


def wire_assets(packet,origin,ep):
    import hashlib
    candidates=[origin['audio_ref']]+origin.get('context_audio_refs',[])
    ordered=[]
    for m in packet['wire']['messages']:
        if isinstance(m['content'],list):
            for item in m['content']:
                if item.get('type')=='input_audio':
                    data=base64.b64decode(item['input_audio']['data']);sha=hashlib.sha256(data).hexdigest()
                    matches=[a for a in candidates if a['sha256']==sha and a['bytes']==len(data)]
                    # Derive wire custody from original pinned audio using the
                    # exact existing prepare_cpu decoder. Store both identities.
                    if not matches:
                        from material import materialize_audio
                        for asset in candidates:
                            raw(asset)
                            if materialize_audio(asset['path'])==data:matches.append(asset)
                    require(len(matches)==1,'actual wire waveform differs from pinned original/context asset')
                    save(Path(ep)/'audio-derivations'/(sha+'.json'),dict(original_ref=matches[0],wire_sha256=sha,wire_bytes=len(data),
                        equality='exact original bytes or original PCM16 materializer bytes',wire_retained_in_packet=True))
                    ordered.append(matches[0])
    require(ordered and any(a['sha256']==origin['audio_ref']['sha256'] for a in ordered),'primary original audio absent from wire mapping')
    return [dict(asset,media_type=asset.get('media_type','audio')) for asset in ordered]
