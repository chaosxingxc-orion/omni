"""Task TRAIN reservations and teacher-forced supply for the existing package owner."""

import math
import re
from pathlib import Path

from finite_actor import objective_mode
from finite_groups import identity, pack_pg_groups
from package_flow import Flow, read
from pg_paths import disjoint_paths
from reward_kernel import check, components, score
from train_sources import TaskTrainSources


class UnresolvedTrainRoute(ValueError):
    """The current TRAIN cursor is waiting for upstream workflow evidence."""


def reserve(cfg, read_ref, *, anchor, environment, upstream, packages, quotas, geometry, before=None,
            resolve=None, distinct_recording_window_packages=None, dispatch=None, debt=None, feedback=None, journal=None, first_error_width=None):
    """Reserve model-independent inputs, before waiting for anchor score tables."""
    streams = TaskTrainSources.from_config(cfg, read_ref)
    cursors = streams.initial() if before is None else before
    slots, bindings, reservations, used = [], {}, [], set()
    indexes={}
    width=first_error_width or sum(quotas.values())

    if dispatch is not None:
        check('shared_dataset_ref' in cfg and distinct_recording_window_packages,
              'ready dispatch requires independent official cursors and fixed recording geometry')
        debt = dict.fromkeys(quotas, 0) if debt is None else dict(debt)
        check(debt.keys()==quotas.keys() and all(type(v) is int for v in debt.values())
              and sum(debt.values())==0, 'invalid carried producer debt')

    def admissible(node, row, *, cached_only=False):
        doc = (dict(schema='omni-shared-train-row-v1', **row) if 'row_index' in row else read_ref(row['input_ref']))
        evidence = row['input_ref']
        if doc['schema'] in ('omni-native-task-recording-v1','omni-shared-train-row-v1'):
            check(resolve is not None, 'stable TRAIN source requires a generation materializer')
            evidence = resolve.cached(node,row,doc) if cached_only else resolve(node,row,doc)
            if cached_only and evidence is None:
                return None
            doc = read_ref(evidence)
        check(doc['schema']=='omni-native-train-candidate-index-v1' and doc['split']=='TRAIN'
              and doc['scope']==node and doc['recording']==row['recording']
              and doc['environment']==environment and doc['upstream']==upstream,
              'wrong candidate source, conditioning version or split')
        check(isinstance(doc['states'], list) and bool(doc['states'])==(doc['disposition']=='admitted'),
              'TRAIN candidate index disagrees with its disposition')
        indexes[node,row['recording']]=doc
        return dict(scope=node,recording=row['recording'],anchor=anchor,disposition=doc['disposition'],
                    evidence_ref=evidence,official_recording=doc.get('source_reference'))

    excluded_recordings=None
    for ordinal in range(packages):
        if distinct_recording_window_packages is not None and ordinal % distinct_recording_window_packages == 0:
            excluded_recordings=set()
        indexes.clear()
        if dispatch is not None:
            from recording_dispatch import mix_package
            from collections import Counter
            def notify(selected, counts):
                if feedback is None:
                    return
                demand = {n:max(0, quotas[n]*min(dispatch['lookahead_packages'],packages-ordinal)
                                +debt[n]-len(selected[n])) for n in quotas}
                totals = {n:Counter(counts[n]) for n in quotas}
                for old in reservations[-dispatch['lookahead_packages']:]:
                    for n in quotas:
                        totals[n].update(old['counts'][n])
                rates = {n:(1+t['admitted'])/(1+sum(t[k] for k in
                    ('admitted','unreachable','missing_label','no_signal'))) for n,t in totals.items()}
                feedback(dict(anchor=anchor, demand=demand, yield_rate=rates))
            saved = journal(ordinal,None) if journal else None
            if saved is None:
                notify(dict.fromkeys(quotas, ()),dict.fromkeys(quotas, {}))
                cached = (lambda n,r:admissible(n,r,cached_only=True)) if hasattr(resolve,'cached') else None
                reservation = mix_package(streams,cursors,quotas,admissible,cached,
                    debt=debt,anchor=anchor,scan_limit=cfg['scan_limit_per_scope'],used=used,
                    excluded_recordings=excluded_recordings,notify=notify,first_error_width=first_error_width)
            else:
                reservation = saved
                check(reservation['anchor']==anchor and reservation['before']==cursors
                      and reservation['quotas']==quotas and reservation['debt_before']==debt
                      and reservation['digest']==identity({k:v for k,v in reservation.items() if k!='digest'}),
                      'stale mixed package reservation')
            debt = reservation['debt_after']
        else:
            reservation = streams.reserve(cursors, quotas, admissible, anchor=anchor,
                                      scan_limit=cfg['scan_limit_per_scope'], used=used,
                                      excluded_recordings=excluded_recordings)
        missing = {node for node, quota in quotas.items() if len(reservation['selected'][node]) != quota}
        if dispatch is not None:
            selected_count=sum(map(len,reservation['selected'].values()))
            if selected_count==width:
                missing.clear()
            elif first_error_width:
                missing=set(quotas)
        if missing:
            deficits = []
            for node in sorted(missing):
                if node in reservation['held']:
                    reason = 'parent evidence pending'
                elif reservation['exhausted'][node]:
                    reason = 'source exhausted'
                else:
                    reason = 'scan limit reached'
                count = len(reservation['selected'][node])
                evidence = dict(sorted(reservation['counts'][node].items()))
                target='' if first_error_width else f'/{quotas[node]}'
                deficits.append(f'{node} {count}{target} ({reason}, {evidence})')
            if dispatch:
                deficits.insert(0,f"{sum(map(len,reservation['selected'].values()))}/{width} distinct ready")
            message = f"TRAIN package {ordinal + 1}/{packages} incomplete: {'; '.join(deficits)}"
            if missing <= reservation['held'].keys() or dispatch is not None and reservation['held']:
                raise UnresolvedTrainRoute(message)
            raise ValueError(message)
        slot = []
        for scope, rows in reservation['selected'].items():
            for row in rows:
                used.add((scope,row['recording']))
                key = scope,row['recording']
                index = indexes[key] if key in indexes else read_ref(row['evidence_ref'])
                if excluded_recordings is not None:
                    excluded_recordings.add(index['source_reference'])
                for state in index['states']:
                    group = identity([scope,row['recording'],state['condition']])
                    check(group not in bindings, 'repeated candidate condition')
                    slot.append(dict(group=group, node=scope, recording=row['recording']))
                    bindings[group] = dict(material_ref=state['material_ref'], condition=state['condition'],
                        recording_ref=index['source_reference'],
                        source=row['source'], source_offset=row['offset'], source_ref=row['evidence_ref'],
                        factor_lengths=state['factor_lengths'])
        pack_pg_groups([bindings[g['group']]['factor_lengths'] for g in slot],geometry)
        if journal and dispatch is not None and saved is None:
            journal(ordinal,reservation)
        cursors = reservation['after']
        reservations.append(reservation)
        slots.append(slot)
    return slots, bindings, reservations


def rows_for(state):
    model = state['model_input']
    if state['node']=='system':
        return zip(model['factors'],state['factors'],strict=True)
    return ((dict(prompt_ids=model['prompt_ids'],positions=model['positions'][str(i)]), event)
            for i,event in enumerate(state['events']))


def factor_lengths(state):
    return [len(inp['prompt_ids'])+len(action['tokens']) for inp,action in rows_for(state)]


def score_inputs(state):
    model = state['model_input']
    return [identity([model['audio'],inp['prompt_ids'],inp['positions'],action['tokens']])
            for inp,action in rows_for(state)]


def verified_material(read_ref, member, binding, generation):
    raw = read_ref(binding['material_ref'])
    proof = read_ref(raw['native_verification_ref'])
    check(raw['schema']=='omni-native-train-candidate-v1' and raw['split']=='TRAIN'
          and raw['scope']==member['node'] and raw['recording']==member['recording']
          and raw['condition']==binding['condition']
          and raw['environment']==generation['environment_digest']
          and raw['upstream']==generation['upstream_vector_digest'], 'wrong native candidate material for slot')
    check(proof['schema']=='omni-native-candidate-verification-v1' and proof['verified'] is True
          and proof.get('verifier')==generation['native_verifier']
          and proof['environment']==generation['environment_digest']
          and proof['upstream']==generation['upstream_vector_digest']
          and proof['content']==identity({k:v for k,v in raw.items() if k!='native_verification_ref'}),
          'native verification does not cover this candidate')
    return raw


def score_header(state, binding, generation):
    return dict(schema='omni-anchor-forced-scores-v1', anchor=generation['anchor'],
                source=generation['anchor_scorer'], condition=state['condition'],
                material=binding['material_ref']['sha256'], inputs=score_inputs(state))


def checked_scores(table, header, action_lengths):
    check(set(table)==set(header)|{'logprob'} and all(table.get(k)==v for k,v in header.items())
          and isinstance(table['logprob'],list) and len(table['logprob'])==len(action_lengths),
          'teacher-forced score table does not address the registered anchor and model inputs')
    for v,n in zip(table['logprob'], action_lengths, strict=True):
        check(isinstance(v,list) and len(v)==n
              and all(type(x) in (int,float) and math.isfinite(x) and x<=0 for x in v),
              'missing/nonfinite conditional token scores')
    return table['logprob']


def compile_state(raw, witness, member, binding, generation, profile):
    """Compile verified candidate inputs using real, matching token score evidence.

    raw is the output of the native candidate verifier, never a serving reply;
    witness contains batched teacher-forced scores from the registered anchor.
    """
    node = member['node']
    header = {k:raw[k] for k in ('scope','recording','condition','environment','upstream')}
    check(raw['schema']=='omni-native-train-candidate-v1' and raw['split']=='TRAIN'
          and header==dict(scope=node,recording=member['recording'],condition=binding['condition'],
                    environment=generation['environment_digest'],upstream=generation['upstream_vector_digest'])
          and raw.get('native_verification_ref') and 'observations' not in raw['model_input'],
          'wrong or unverified native candidate material')
    actions = raw['factors'] if node=='system' else raw['events']
    eos = set(profile['panel']['accepted_stop_ids'])
    limits = generation['completion_tokens_by_node']
    for action in actions:
        selected_node = action['node'] if node=='system' else node
        ids = action['tokens']
        limit = limits[selected_node]
        check(isinstance(ids,list) and 0<len(ids)<=limit and all(type(i) is int and i>=0 for i in ids)
              and not set(ids[:-1])&eos
              and (ids[-1] in eos or len(ids)==limit), 'action is not a complete EOS/horizon event')
    check(actions and raw['events'],'no verified action support')
    state = dict(member,anchor=generation['anchor'], probability_source='teacher_forced',
        model_input=dict(raw['model_input']), events=[], condition=raw['condition'],
        native_verification_ref=raw['native_verification_ref'])
    if node=='system':
        state['factors'] = [dict(a) for a in actions]
        state['events'] = [dict(e) for e in raw['events']]
        disjoint_paths(state['events'],state['factors'])
        check(all(action['prompt']==identity(inp['prompt_ids']) for inp,action in rows_for(state)),
              'system action was validated on a different conditional prompt')
    else:
        check(len({tuple(e['tokens']) for e in raw['events']})==len(raw['events']),
              'repeated complete action event')
        for e in raw['events']:
            if node=='D':
                metric = 'system_terminal'
                check(e['terminal']=='native_d' and e.get('terminal_identity'),
                      'D event missing native terminal')
                parts = {metric:e['terminal_joint']}
            else:
                parts = components(node,profile['tasks'][node],raw['online'],raw['labels'],e['output'])
            state['events'].append(dict(tokens=e['tokens'],reward=score(parts,profile['tasks'][node]['reward'])))
        state['prompt'] = identity(state['model_input']['prompt_ids'])
    expected = score_header(state,binding,generation)
    keys = expected['inputs']
    vectors = state['factors'] if node=='system' else state['events']
    scores = checked_scores(witness,expected,[len(a['tokens']) for a in vectors])
    for a,v in zip(vectors,scores,strict=True):
        a['anchor_logp'] = math.fsum(v)
    if node=='system':
        for e in state['events']:
            check(type(e['reward']) in (int,float) and 0<=e['reward']<=1, 'unbounded terminal utility')
            e['anchor_logp'] = math.fsum(state['factors'][j]['anchor_logp'] for j in e['factors'])
    mass = math.fsum(math.exp(e['anchor_logp']) for e in state['events'])
    check(0<mass<=1 and len({e['reward'] for e in state['events']})>1,
          'overlapping, underflowed or uninformative offline support')
    rows = [dict(episode=identity([member['group'],j]), request=identity([member['group'],j,key]),
                 **{'factor' if node=='system' else 'event':j}) for j,key in enumerate(keys)]
    state['rows'] = rows
    state['model_input']['owner'] = dict(boot=generation['producer_boot'],run=generation['run'],
                                         attempt='teacher_forced')
    state['anchor_score_identity'] = identity(witness)
    return state


class TeacherForcedProducer:
    """Supply branch of the existing finite package owner, protocol/ordinal unchanged."""

    def __init__(self, flow, bindings, profile, objective, score_root, read_ref, *, authorize=None,
                 scoring_boot=None):
        self.flow, self.bindings, self.profile, self.read_ref = flow, bindings, profile, read_ref
        self.root, self.authorize = Path(score_root), authorize
        self.scoring_boot = scoring_boot
        check(self.root.is_absolute() and self.root==self.root.resolve()
              and (not self.root.exists() or self.root.is_dir())
              and flow.g.get('supply')=='teacher_forced' and flow.g['source_digest']==identity(bindings)
              and flow.g['contract']==identity([objective,profile])
              and objective_mode(profile['loss_mix'])=='finite_policy_gradient',
              'wrong owner or direct PG contract')
        check(set(bindings)=={v['group'] for slot in flow.g['slots'] for v in slot},
              'offline state membership differs from registered TRAIN cursors')

    def seal_if_ready(self, hot, ordinal):
        flow = self.flow
        path = flow.index(hot,'sealed',ordinal)
        if path.is_file():
            manifest = read(path)
            flow._check_manifest(manifest,ordinal)
            check((hot/'payload'/manifest['content']).stat().st_size==manifest['bytes'],
                  'sealed offline package unavailable')
            return manifest
        if self.scoring_boot is not None:
            from pg_anchor_handoff import score_receipt
            ready = self.root/flow.key/('SLOT-%06d.json' % ordinal)
            if not ready.is_file():
                return None
            check(ready==ready.resolve() and read(ready)==score_receipt(flow,ordinal,self.scoring_boot),
                  'wrong transferred score receipt')
        wanted = []
        for member in flow.slot(ordinal):
            gid = member['group']
            check(re.fullmatch('[a-f0-9]{64}',gid) is not None,'invalid offline action address')
            table = self.root/flow.key/(gid+'.json')
            if not table.is_file():
                return None
            check(table==table.resolve(),'redirected offline anchor table')
            wanted.append((member, self.bindings[gid], table))

        def states():
            files = {}
            lengths = []
            for member,binding,table in wanted:
                raw = verified_material(self.read_ref,member,binding,flow.g)
                state = compile_state(raw,read(table),member,binding,flow.g,self.profile)
                actual_lengths=factor_lengths(state)
                check(actual_lengths==binding['factor_lengths'], 'factor geometry differs from reserved material index')
                model = state['model_input']
                blob = model.pop('audio_blob',None)
                if model['audio'] in files:
                    check(blob is None or blob==files[model['audio']], 'conflicting audio feature payload')
                else:
                    check(blob is not None, 'missing audio feature payload')
                    files[model['audio']] = model['audio_blob'] = blob
                lengths.append(actual_lengths)
                yield state
            pack_pg_groups(lengths,flow.g['actor_geometry'])

        return flow.seal(hot,ordinal,states(),fence=flow.g['fence'],authorize=self.authorize)
