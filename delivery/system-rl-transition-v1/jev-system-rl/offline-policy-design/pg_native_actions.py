"""Construct and verify fixed Omni actions using the existing business parsers.

These are teacher-forcing candidates, not sampled completions. No request,
provider receipt, behavior log probability or terminal observation is minted.
"""
from collections import Counter
from itertools import permutations
import json

from finite_groups import identity
from reward_kernel import check, components, score


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def distinct(values, limit):
    check(type(limit) is int and limit >= 2, 'candidate action budget too small')
    return list(dict.fromkeys(values))[:limit]


def candidate_texts(packet, labels, limit):
    """Deterministic shortlisted outputs, after the native input is rendered."""
    node = packet['stage']
    if node == 'P':
        labels_by_index = [v['label'] for v in packet['ranking']]
        k = packet['wire']['response_format']['json_schema']['schema']['maxItems']
        check(len(set(labels_by_index)) == len(labels_by_index) and type(k) is int
              and 0 <= k <= len(labels_by_index), 'invalid P numbered input')
        if not k or labels['gold_intent_id'] not in labels_by_index:
            return []
        g = labels_by_index.index(labels['gold_intent_id']) + 1
        other = [i for i in range(1,len(labels_by_index)+1) if i!=g]
        # Place one legal candidate at each reward tier before adding variants.
        seqs = [other[:i]+[g]+other[i:k-1] for i in range(k)]
        if len(other)>=k:
            seqs.append(other[:k])
        for item in permutations(range(1,len(labels_by_index)+1),k):
            row=list(item)
            if row not in seqs:
                seqs.append(row)
                if len(seqs)>=limit:
                    break
        return distinct(map(compact,seqs),limit)
    if node=='S1':
        universe=packet['allowed_types']
        gold=set(labels['present_types'])
        check(universe and len(set(universe))==len(universe) and gold<=set(universe),'foreign S1 label')
        def render(selected):
            style=packet.get('s1_candidate_presentation')
            ordered=[t for t in universe if t in selected]
            if style=='binary_marking_v1':
                return ' '.join('1' if t in selected else '0' for t in universe)
            if style=='type_marking_v1':
                return compact(dict(slot_type_presence={t:t in selected for t in universe}))
            return compact(dict(slot_types=ordered))
        return distinct(map(render,[gold,*(gold^{t} for t in universe),set()]),limit)
    check(node=='S2' and packet['allowed_types']==[packet['branch']], 'unexpected extraction branch')
    typ=packet['branch']
    values=labels['slots'][typ]
    check(labels['value_annotation_mask']=={typ:True}
          and all(isinstance(v,str) and v.strip() for v in values), 'unknown S2 supervision')
    # No guessed slot values. Empty and omission/excess-count are useful strict
    # value/occurrence comparisons, including a known empty annotation.
    variants=[values, []]
    variants.extend(values[:i]+values[i+1:] for i in range(len(values)))
    if values:
        variants.append([*values,values[-1]])
    # A known empty with no actual false-positive alternative is valid, but
    # this construction alone cannot yield a useful F1 contrast for that row.
    return distinct((compact(dict(values=v)) for v in variants),limit)


def constructed_reply(packet, text):
    """Private argument for the native parser; has no provider receipt."""
    return dict(text=text, finish_reason='stop', request_id=packet['request_id'],
                wire_sha256=packet['wire_sha256'])


def parse_local(session, packet, text):
    from cohort_capture import normalized
    node=packet['stage']; reply=constructed_reply(packet,text)
    parsed=(session.parse_p([packet],[reply]) if node=='P'
            else session.parse_s(node,[packet],[reply])[0])
    return normalized(packet,parsed,reply,[])


def d_candidate_texts(packet, limit, *, gold=None, gold_intent=None, coverage=None):
    """Only keep/drop/reorder verified evidence; never introduce gold values."""
    source=packet['packet']
    ids=[v['candidate_id'] for v in source['P']['candidates']]
    check(ids and len(set(ids))==len(ids), 'D has no legal intent')
    parts=source['evidence']['entities']
    entities=[]; unused=[]
    for e in parts:
        ref=dict(request_id=e['source_request_id'],local_mention_index=e['local_mention_index'])
        if e['filler'] is None:
            unused.append(ref)
            continue
        entities.append(dict(type=e['type'],filler=e['filler'],
                             value_origin='s2_preserved',upstream_refs=[ref]))
    def render(cid, indices):
        keep=set(indices)
        return compact(dict(candidate_id=cid, entities=[entities[i] for i in indices],
                            rejected_refs=unused+[e['upstream_refs'][0] for i,e in enumerate(entities) if i not in keep]))
    all_indices=list(range(len(entities)))
    candidates=[]
    if gold is not None:
        needed=Counter((e['type'],e['filler']) for e in gold['entities'])
        matched=[]
        for i,e in enumerate(entities):
            key=e['type'],e['filler']
            if needed[key]>0:
                matched.append(i)
                needed[key]-=1
        missing_values=bool(+needed)
        missing_intent=gold_intent not in ids
        if coverage is not None:
            coverage['D_parent_paths']+=1
            coverage['D_missing_gold_intent']+=int(missing_intent)
            coverage['D_missing_gold_values']+=int(missing_values)
            coverage['D_gold_supported_by_parents']+=int(not missing_intent and not missing_values)
        if not missing_values and not missing_intent:
            candidates.append(render(gold_intent,matched))
            # Keep a contrasting legal action even for a two-action budget.
            if len(ids)>1:
                candidates.append(render(next(cid for cid in ids if cid!=gold_intent),matched))
            elif matched:
                candidates.append(render(gold_intent,matched[:-1]))
    candidates.extend(render(cid,all_indices) for cid in ids)
    candidates.extend(render(cid,[]) for cid in ids if entities)
    candidates.extend(render(cid,all_indices[:i]+all_indices[i+1:])
                      for i in all_indices for cid in ids)
    return distinct(candidates,limit)


def verify_d(runtime, packet, texts, gold, scorer, *, gold_intent):
    """One native wire check, then original parsing and official contribution per action."""
    check(packet['stage']=='D' and packet==runtime.request(packet['packet']), 'foreign D wire/evidence')
    def mentions(answer):
        return Counter((e['type'],e['filler']) for e in answer['entities'])
    verified=[]
    target=mentions(gold)
    for text in texts:
        parsed=runtime.parse(text,packet['packet'])
        check(not parsed['provenance_audit_errors'], 'D candidate does not preserve actual evidence')
        row=dict(status='valid',answer=parsed['answer'])
        answer,valid=scorer.answer(row)
        check(valid, 'native D projection did not pass the official answer contract')
        counts=scorer.contribution(gold,row)
        joint=int(bool(counts['scenario_action_exact']) and mentions(answer)==target)
        check(gold['scenario']+'_'+gold['action']==gold_intent, 'official gold/intent mismatch')
        proof=dict(source='constructed_native_d',wire=packet['wire_sha256'],text=identity(text),
                   evidence=parsed['evidence_sha256'],answer=identity(answer),counts=counts,joint=joint,
                   scorer=scorer.scorer_pin['sha256'])
        verified.append(dict(text=text,reward=float(joint),terminal='native_d',terminal_joint=joint,
                             terminal_identity=identity(proof),proof=proof))
    return verified


def local_events(session, packet, annotation, config, limit, *, observed_text=None):
    """Read gold only after rendering the packet; require distinct utilities."""
    from cohort_capture import labels_for
    node=packet['stage']
    online,_=parse_local(session,packet,'')
    labels=labels_for(node,online,annotation)
    if labels is None or node=='S2' and not all(labels['value_annotation_mask'].values()):
        return 'missing_label',None
    if node=='P':
        labels=dict(gold_intent_id=labels['intent'])
    texts=candidate_texts(packet,labels,limit)
    if not texts:
        return 'unreachable',None
    if observed_text and observed_text not in texts:
        texts=[texts[0],observed_text,*texts[1:]][:limit]
    events=[]
    for text in texts:
        checked,output=parse_local(session,packet,text)
        check(checked==online,'candidate changed its conditioning input')
        reward=score(components(node,config,online,labels,output),config['reward'])
        events.append(dict(text=text,output=output,reward=reward))
    if len({e['reward'] for e in events})<2:
        return 'no_signal',None
    return 'admitted',dict(online={k:v for k,v in online.items() if k not in ('messages','audio_assets')},
                           labels=labels,events=events)
