"""Materialize native candidates and factored paths for the existing PG producer."""
import base64
from collections import Counter
import hashlib
from dataclasses import dataclass
import json

from finite_groups import identity
from package_flow import put
from pg_native_actions import d_candidate_texts, local_events, verify_d
from pg_paths import disjoint_paths
from reward_kernel import check


@dataclass(frozen=True)
class VerifiedRoute:
    parents: tuple
    packet: dict
    runtime: object
    closure_digest: str


@dataclass(frozen=True)
class VerifiedSelection:
    sample_id: str
    parents: tuple
    replies: tuple
    s2_packets: tuple


def official_train_annotation(bound, sample):
    """Read supervision from the committed TRAIN record, not a shard-side copy."""
    check(sample['split']=='TRAIN','only official TRAIN supervision can train')
    rid=sample['reference_id']
    row, ref=bound.row(rid)
    check(ref['reference_id']==rid and all(sample[k]==ref[k] for k in
          ('source_id','domain','recording_file','source_record_sha256')),
          'native sample differs from the committed official recording')
    scenario,action=row.get('scenario'),row.get('action')
    check(all(isinstance(v,str) and v for v in (scenario,action)), 'official TRAIN intent missing')
    return dict(recording_ref_id=rid,source_record_sha256=ref['source_record_sha256'],
                scenario=scenario,action=action,gold_intent_id=scenario+'_'+action,
                tokens=row.get('tokens'),entities=row.get('entities'))


def _observed(session, sample, packets, envelopes, node, expected_activation):
    sid=sample['sample_id']; collection=session.collector(sid)
    check({p['request_id'] for p in packets}==set(envelopes) and len(packets)==len(envelopes),
          'missing or extraneous native predecessor')
    parents=[];replies=[]
    for packet in packets:
        envelope=envelopes[packet['request_id']]
        reply=session.original.verify_observed(collection,node,packet,envelope)
        check(packet['stage']==node and packet['sample_id']==sid and reply['wire_sha256']==packet['wire_sha256']
              and reply['finish_reason']=='stop' and isinstance(reply['text'],str),
              'incomplete or foreign upstream selection')
        journal=collection.reader.doc(envelope['response_ref'])
        raw=base64.b64decode(journal['response_b64'],validate=True)
        check(hashlib.sha256(raw).hexdigest()==reply['response_sha256'], 'native upstream response bytes changed')
        payload=json.loads(raw)
        check(payload.get('model')==packet['wire']['model'], 'upstream response model differs from the native wire')
        activation=payload.get('omni_sampling_activation')
        check(activation in expected_activation, 'upstream response lacks its registered policy activation')
        item=dict(packet=packet,text=reply['text'],finish_reason=reply['finish_reason'],
                  receipt_identity=identity([envelope,reply['response_sha256']]),
                  activation=activation)
        if node=='S1':
            parsed=session.parse_s('S1',[packet],[reply])[0]
            check(parsed['status'] in ('valid_empty','valid_nonempty'), 'unresolved S1 fold')
            item['selected_types']=parsed['selected_types']
        parents.append(item)
        replies.append(dict(reply,native_envelope=envelope))
    return parents,replies


def verified_selection(session, sample, prepared, s1_envelopes, activations):
    """S2 depends only on original S1 evidence, never on P or a prior S2 output."""
    sid=sample['sample_id']
    check(sample['split']=='TRAIN' and prepared['sample_id']==sid and
          prepared['reference_id']==sample['reference_id'] and not session.spec['synthetic'],
          'unqualified source for Omni TRAIN route')
    s1=prepared['S1']
    check(s1 and all(p['stage']=='S1' for p in s1),'wrong native parent geometry')
    parents,sr=_observed(session,sample,s1,s1_envelopes,'S1',activations['S1'])
    s2=session.s2(prepared,sr,s1)
    return VerifiedSelection(sid,tuple(parents),tuple(sr),tuple(s2))


def verified_route(session, sample, prepared, observed, activations):
    """Regenerate the same downstream path from a real native journal.

    The provided session must be scoped to the original journal identity and
    an isolated local closure root. An unresolved/mismatching reply is not
    converted to an empty decision or a policy negative.
    """
    sid=sample['sample_id']
    check(sample['split']=='TRAIN' and prepared['sample_id']==sid
          and prepared['reference_id']==sample['reference_id'] and not session.spec['synthetic']
          and set(observed)=={'P','S1','S2'}, 'unqualified source for Omni TRAIN route')
    p=[prepared['P']]
    sel=verified_selection(session,sample,prepared,observed['S1'],activations)
    pp,pr=_observed(session,sample,p,observed['P'],'P',activations['P'])
    s2=list(sel.s2_packets)
    sp,sr=_observed(session,sample,s2,observed['S2'],'S2',activations['S2'])
    parents=[*pp,*sel.parents,*sp]
    stages=dict(prepare=dict(status='done',output={'prepared':prepared}))
    for node,packets,replies in (('P',p,pr),('S1',prepared['S1'],list(sel.replies)),('S2',s2,sr)):
        stages[node]=dict(status='done',transport_packets=packets,transport_replies=replies)
    source=session.close_source(sample,stages)
    d,=session.d(sample,source)
    check(d['stage']=='D' and d['sample_id']==sid and not source['synthetic'],'invalid original D route')
    return VerifiedRoute(tuple(parents),d,session.runtime[sid],source['closure']['sha256'])


class Material:
    def __init__(self, *, prepare, positions, tokenizer, horizons, accepted_stop_ids, eos, context_limit, feature_bins,
                 decision_prompt=None):
        check(type(eos) is int and eos in accepted_stop_ids and set(horizons)=={'P','S1','S2','D'}
              and all(type(n) is int and n>0 for n in (*horizons.values(),context_limit,feature_bins)),
              'incomplete token/feature contract')
        self.prepare,self.positions,self.tokenizer=prepare,positions,tokenizer
        self.stop,self.eos,self.horizons=set(accepted_stop_ids),eos,horizons
        self.context,self.bins=context_limit,feature_bins
        self.decision_prompt=decision_prompt
        self.ready,self.audio,self.blob={},None,None
        self.decision_inputs={}
        self.coverage=Counter()

    def scope(self, scope, session, sample, annotation, task_profile, limits, *, routes=(), scorer=None, sites=None):
        """Produce all admissible native conditions for one task-specific TRAIN row."""
        from cohort_capture import labels_for
        from curriculum import fold_gate
        check(sample['split']=='TRAIN' and not session.spec['synthetic'] and
              annotation['recording_ref_id']==sample['reference_id'] and
              annotation['source_record_sha256']==sample['source_record_sha256'],
              'foreign or non-TRAIN gold annotation')
        annotation=dict(annotation,sample_id=sample['sample_id'])
        sid=sample['sample_id']
        check(scope in ('P','S1','S2','D','system'), 'unknown native task scope')
        if scope=='S2':
            check(all(isinstance(r,VerifiedSelection) and r.sample_id==sid for r in routes), 'unqualified S1 route')
        else:
            check(all(isinstance(r,VerifiedRoute) and r.packet['sample_id']==sid for r in routes), 'unqualified D route')
        if scope in ('S2','D','system') and not routes:
            return 'unresolved', []
        if scope in ('D','system') and labels_for('D',{},annotation) is None:
            return 'missing_label', []
        if scope=='system':
            status,payload=self.system(routes,annotation,scorer,limits['D'])
            return status, [] if payload is None else [(identity(sorted(r.closure_digest for r in routes)),payload)]
        if scope=='D':
            if sites is not None:
                check(len(routes)==len(sites)==1 and routes[0].packet['branch']==sites[0]['branch']
                      and routes[0].packet['wire_sha256']==sites[0]['original_wire'],
                      'failed D decision does not match reconstructed native input')
            rows=[(r.closure_digest,*self.decision(r.runtime,r.packet,annotation,scorer,limits['D'])) for r in routes]
        else:
            packets={}
            if scope in ('P','S1'):
                if session.source_policy(sample)['disposition']!='included':
                    return 'unreachable',[]
                session.encoder(sample)
                prepared=session.prepare(sample)['prepared']
                calls=(session.p(prepared,session.retrieve(sample)) if scope=='P' else session.s1(prepared))
                packets={identity([p['stage'],p['branch'],p['wire_sha256']]):p for p in calls}
            else:
                # Admission for slot extraction is conditioned on correct S1
                # folds, not on a slot type injected from the annotation.
                for r in routes:
                    eligible=set()
                    for item in r.parents:
                        p=item['packet']
                        if p['stage']!='S1':
                            continue
                        labels=labels_for('S1',dict(type_universe=p['allowed_types']),annotation)
                        if labels is not None and fold_gate(labels['present_types'],item['selected_types'],p['allowed_types']):
                            eligible.update(item['selected_types'])
                    for p in r.s2_packets:
                        if p['branch'] in eligible:
                            key=identity([p['stage'],p['branch'],p['wire_sha256']])
                            packets.setdefault(key,p)
                if not packets:
                    return ('missing_label' if labels_for('S1',dict(type_universe=[]),annotation) is None
                            else 'unreachable'), []
            if sites is not None:
                wanted={(s['branch'],s['original_wire']) for s in sites}
                packets={key:p for key,p in packets.items()
                         if (p['branch'],p.get('original_packet',p)['wire_sha256']) in wanted}
                check(len(packets)==len(wanted),'failed TRAIN decision does not match reconstructed native input')
            observed={(s['branch'],s['original_wire']):s['observed_text'] for s in sites or ()}
            rows=[(key,*self.node(session,p,annotation,task_profile,limits[scope],
                                  observed_text=observed.get((p['branch'],p.get('original_packet',p)['wire_sha256'])))) for key,p in packets.items()]
        chosen=[(key,payload) for key,status,payload in rows if status=='admitted']
        if chosen:
            return 'admitted',chosen
        failed={status for _,status,_ in rows}
        return ('missing_label' if 'missing_label' in failed else 'unreachable' if failed=={'unreachable'}
                else 'no_signal'),[]

    def action(self, packet, text, *, observed_stop=None):
        """Exact prompt and action tokenization, independent of generation."""
        sid=packet['sample_id']; node=packet['stage']; wire=packet['wire_sha256']
        check(wire==identity(packet['wire']), 'native packet wire changed')
        if node=='D' and self.decision_prompt is not None:
            if wire not in self.decision_inputs:
                self.decision_inputs[wire]=self.decision_prompt(packet)
            packet=self.decision_inputs[wire]
        body=packet['wire']
        key=(sid,identity([body['messages'],body.get('chat_template_kwargs'),
                           body.get('add_generation_prompt'),body.get('continue_final_message')]))
        if key not in self.ready:
            prepared=self.prepare(packet)
            enc=prepared['encoded']
            ids=enc['input_ids'][0].tolist()
            if node=='D' and self.decision_prompt is not None and len(ids)+self.horizons[node]>self.context:
                self.ready[key]=None
                self.coverage['D_serving_context_overflow']+=1
                return None
            import torch
            from safetensors.torch import save
            mm={k:enc[k].cpu().contiguous() for k in ('input_features','feature_attention_mask')}
            feature, mask=mm['input_features'],mm['feature_attention_mask']
            check(ids and feature.ndim==3 and feature.shape[:2]==(1,self.bins)
                  and tuple(mask.shape)==(1,feature.shape[-1]) and mask.sum()>0
                  and bool(torch.isfinite(feature).all()) and bool(((mask==0)|(mask==1)).all()),
                  'invalid native processor features')
            raw=save(dict(sorted(mm.items())))
            audio=hashlib.sha256(raw).hexdigest()
            if self.audio is None:
                self.audio=audio; self.blob=base64.b64encode(raw).decode('ascii')
            check(self.audio==audio,'one recording has different native processor audio')
            self.ready[key]=(prepared,ids)
        if self.ready[key] is None:
            return None
        prepared,ids=self.ready[key]
        # Re-encoding observed text gives a constructed current token event, not
        # observed behavior tokens. Decode again to preserve parser semantics.
        tokens=self.tokenizer.encode(text,add_special_tokens=False)
        if (not tokens or self.stop.intersection(tokens) or
            self.tokenizer.decode(tokens,skip_special_tokens=True,clean_up_tokenization_spaces=False)!=text):
            self.coverage[f'{node}_invalid_token_event']+=1
            return None
        eos=self.eos if observed_stop is None else observed_stop
        check(eos in self.stop,'unknown stop law')
        tokens=[*tokens,eos]
        if len(tokens)>self.horizons[node] or len(ids)+len(tokens)>self.context:
            self.coverage[f'{node}_over_completion' if len(tokens)>self.horizons[node] else f'{node}_over_context']+=1
            return None
        import torch
        pos=self.positions(prepared,tokens)
        check(tuple(pos.shape)==(3,len(ids)+len(tokens)) and pos.dtype==torch.long,
              'native position encoder changed')
        return tokens,dict(prompt_ids=ids,positions=pos.tolist())

    def node(self, session, packet, annotation, profile, limit, *, observed_text=None):
        disposition,payload=local_events(session,packet,annotation,profile,limit,observed_text=observed_text)
        if disposition!='admitted':
            return disposition,None
        return self._simple(packet,payload)

    def _simple(self, packet, payload):
        events, positions = [], {}
        for row in payload['events']:
            encoded=self.action(packet,row['text'])
            if encoded is None:
                continue
            tokens,inputs=encoded
            positions[str(len(events))]=inputs['positions']
            events.append(dict(tokens=tokens,**{k:v for k,v in row.items() if k!='text'}))
        if len({e['reward'] for e in events})<2:
            return 'no_signal',None
        return 'admitted',dict(payload,events=events,model_input=dict(audio=self.audio,audio_blob=self.blob,
                               prompt_ids=inputs['prompt_ids'],positions=positions))

    def decision(self, runtime, packet, annotation, scorer, limit):
        gold=scorer.gold(annotation)
        target=annotation['gold_intent_id']
        rows=self.d_events(runtime,packet,gold,target,scorer,limit)
        return self._simple(packet,dict(events=rows))

    def d_events(self, runtime, packet, gold, target, scorer, limit):
        texts=d_candidate_texts(packet,limit,gold=gold,gold_intent=target,coverage=self.coverage)
        rows=verify_d(runtime,packet,texts,gold,scorer,gold_intent=target)
        rows=list(rows)
        self.coverage['D_candidate_rows']+=len(rows)
        self.coverage['D_positive_rows']+=sum(r['reward']==1 for r in rows)
        return rows

    def system(self, routes, annotation, scorer, limit):
        """A route contains native verified parents and their resulting D wire.

        Alternate upstream routes can be admitted only after independently
        obtaining that route's real harness evidence. Missing routes remain
        unknown; D alternatives never become observations.
        """
        unique_events, factors, factor_inputs, lookup = {}, [], [], {}
        gold=scorer.gold(annotation)

        def intern(packet, text, parents, provenance):
            encoded=self.action(packet,text)
            if encoded is None:
                return None
            tokens,inp=encoded
            f=dict(node=packet['stage'],site=packet['branch'],prompt=identity(inp['prompt_ids']),
                   parents=parents,tokens=tokens)
            k=identity(f)
            if k not in lookup:
                lookup[k]=len(factors);factor_inputs.append(inp)
                factors.append(dict(f,condition_wire=packet['wire_sha256'],provenance=provenance))
            else:
                # Sampling seeds and request identifiers may differ between
                # observations. Teacher forcing uses the actual prompt, audio,
                # positions and action tokens, with parent actions bound in f.
                check(factor_inputs[lookup[k]]==inp,
                      'same action address has conflicting model inputs')
            return lookup[k]

        for route in routes:
            check(isinstance(route,VerifiedRoute),'system route has no native closure')
            upstream=route.parents
            prefix=[]; selected={}
            for item in upstream:
                packet=item['packet']; n=packet['stage']
                check(n in ('P','S1','S2') and item['receipt_identity'] and item['finish_reason']=='stop',
                      'unverified or nonterminal upstream action')
                parents=sorted(selected.get(packet['branch'],[])) if n=='S2' else []
                check(n!='S2' or parents, 'S2 has no verified S1 parent')
                j=intern(packet,item['text'],parents,dict(kind='verified_observed_text_retokenized',
                         receipt_identity=item['receipt_identity'],activation=item['activation']))
                if j is None:
                    break
                prefix.append(j)
                for typ in item.get('selected_types',[]):
                    check(n=='S1','only S1 routes types')
                    selected.setdefault(typ,[]).append(j)
            else:
                packet=route.packet
                check(packet['sample_id']==annotation['sample_id'] and all(
                      i['packet']['sample_id']==packet['sample_id'] for i in upstream),'foreign system recording')
                target=annotation['gold_intent_id']
                rows=self.d_events(route.runtime,packet,gold,target,scorer,limit)
                for row in rows:
                    j=intern(packet,row['text'],prefix.copy(),dict(kind='constructed_native_d',closure=route.closure_digest))
                    if j is not None:
                        key=(*prefix,j)
                        event=dict(factors=list(key),**{k:v for k,v in row.items() if k!='text'})
                        prior=unique_events.setdefault(key,event)
                        if prior is not event:
                            check(all(prior[k]==event[k] for k in ('reward','terminal','terminal_joint'))
                                  and all(prior['proof'][k]==event['proof'][k] for k in ('answer','counts','scorer')),
                                  'duplicate system action path has conflicting terminal outcome')
        events=list(unique_events.values())
        upstream_paths=len({tuple(e['factors'][:-1]) for e in events})
        self.coverage['system_upstream_paths']+=upstream_paths
        if upstream_paths<2:
            # Different D outputs on one fixed upstream route are D-local
            # evidence. Hold this system row for a second verified prefix.
            return 'unresolved',None
        if len({e['reward'] for e in events})<2:
            return 'no_signal',None
        # A route rejected for horizon may have interned several factors before
        # encountering the missing action. Remove the unused prefix from support.
        use=sorted({j for e in events for j in e['factors']})
        index={fi:j for j,fi in enumerate(use)}
        remap=lambda ids:[index[j] for j in ids]
        factors=[dict(factors[j],parents=remap(factors[j]['parents'])) for j in use]
        events=[dict(e,factors=remap(e['factors'])) for e in events]
        disjoint_paths(events,factors)
        return 'admitted',dict(events=events,factors=factors,model_input=dict(
            audio=self.audio,audio_blob=self.blob,factors=[factor_inputs[j] for j in use]))


def seal_material(root, scope, sample, states, disposition, binding, *, pin, coverage=None, first_error_ref=None):
    """Return a native candidate index reference for the configured task TRAIN shard."""
    from pg_producer import factor_lengths
    check(sample['split']=='TRAIN' and root==root.resolve()
          and bool(states)==(disposition=='admitted'), 'only verified TRAIN material can be sealed')
    sid=sample['sample_id']
    header=dict(scope=scope, split='TRAIN', recording=sid, environment=binding['environment'],
                upstream=binding['upstream'])
    roster=[]
    for condition,payload in states:
        content=dict(schema='omni-native-train-candidate-v1', **header,condition=condition,**payload)
        attestation = dict(schema='omni-native-candidate-verification-v1',verified=True,
            environment=binding['environment'],upstream=binding['upstream'],
            verifier=binding['verifier'],content=identity(content))
        proof = root/'proof'/(identity(attestation)+'.json')
        put(proof,attestation)
        material = dict(content,native_verification_ref=pin(proof))
        path = root/'material'/(identity(material)+'.json')
        put(path,material)
        roster.append(dict(condition=condition,material_ref=pin(path),factor_lengths=factor_lengths(dict(content,node=scope))))
    value=dict(schema='omni-native-train-candidate-index-v1',**header,source_reference=sample['reference_id'],
               states=roster,disposition=disposition)
    if first_error_ref is not None:
        value['first_error_ref']=first_error_ref
    if coverage is not None:
        value['coverage']=dict(coverage)
    path=root/'index'/(identity(value)+'.json')
    put(path,value)
    return pin(path)
