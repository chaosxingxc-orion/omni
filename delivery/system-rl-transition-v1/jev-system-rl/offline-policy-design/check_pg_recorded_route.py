"""Exercise recorded parent replay against the original sampler and journal verifier."""
import base64
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from cohort_capture import business_scope, sample_packet, seal_native_parents
from cohort_io import BASE, digest, load, pin
from dependencies import HERE
from package_roles import pinned
from pg_materialize_shard import bind_recorded, capture_route_lookup, route_witness
from pg_native_material import verified_selection


class Adapter:
    # Keep the P original-parser seam used by bind_p; S1 and S2 inputs below
    # stand in for the harness renderer, with a real captured packet overlay.
    def parse_p(self, packet, reply):
        return packet['wire']['response_format']['json_schema']['schema']['maxItems']

    def prepare_s1(self, recording):
        return [recording['S1']]

    def prepare_s2(self, recording, packets, replies):
        assert packets == self.prepare_s1(recording) and replies[0]['text'] == '["date"]'
        return {}, [recording['S2']]


def run(root):
    with business_scope():
        business = load(HERE/'business_recording.py','business')
        entry = load(BASE/'configured-collection-integration/entry.py','pg_replay_entry')
        protocol = load(BASE/'rollout-capture-contract/capture.py','pg_test_capture_protocol')
        profile = json.loads((BASE/'rollout-capture-contract/CONFIG.json').read_bytes())['profile']
        protocol.validate_profile(profile)
        phases=('P','S1','S2','D')
        capture_root,hot = root/'source',root/'hot'
        source = capture_root/'groups'/'0'/'episode-0'
        source.mkdir(parents=True);hot.mkdir()

        def put(path, doc):
            path.write_bytes(entry.canonical(doc))
            return pin(path)

        journal = dict(run_id='original-run',attempt_id='recording-1:e0',arm='fresh',
                       protocol_hash=digest(profile),split_identity_hash='train')
        sample = dict(sample_id='recording-1',reference_id='reference-1',split='TRAIN')
        def plain(stage, branch):
            wire = dict(model='qwen3-omni-30b-a3b-instruct',messages=[dict(role='user',content='日期')],max_tokens=64)
            return dict(stage=stage,branch=branch,wire=wire,wire_sha256=entry.sha(entry.canonical(wire)),
                        sample_id=sample['sample_id'],version='frozen-renderer',request_id='plain-'+stage)

        def sampled(packet, parents):
            stage=packet['stage'];branch=packet['branch']
            meta=dict(group_id='group-1',episode_id=journal['attempt_id'],node=stage,
                fold=branch if stage=='S1' else None,attempt_id=journal['attempt_id'],replicate=0,
                seed=8,parents=parents,run_id=journal['run_id'],boot_id='original-boot',
                query_id=sample['sample_id'],split='TRAIN')
            if stage=='S2':meta['slot_type']=branch
            return sample_packet(packet,profile,meta,protocol,{stage:32})

        s1,s2 = plain('S1','fold-00'), plain('S2','date')
        old1 = sampled(s1,[])
        old2 = sampled(s2,[old1['request_id']])
        prep = dict(sample,recording=dict(S1=s1,S2=s2),S1=[old1],audio_sha256='audio',audio_object_sha256='audio-object')
        act = dict(activation_sha256='a',adapter_id=3,policy_version='old',adapter_sha256='weights')
        payload = {k:old1[k] for k in ('stage','request_id','wire_sha256','version')}
        wire = put(source/'wire.json',old1['wire'])
        intent = put(source/'intent.json',dict(schema='saea-contact-intent-v1',sample_id=sample['sample_id'],
                     request_id=old1['request_id'],identity=journal,payload=payload,
                     request_sha256=entry.sha(entry.canonical(payload))))
        body = entry.canonical(dict(model=old1['wire']['model'],choices=[dict(finish_reason='stop',message=dict(content='["date"]'))],
                                     omni_sampling_activation=act))
        response = put(source/'response.json',dict(schema='saea-contact-response-v1',request_id=old1['request_id'],
            identity=journal,intent_sha256=intent['sha256'],request_sha256=entry.sha(entry.canonical(payload)),
            response_b64=base64.b64encode(body).decode(),response_sha256=entry.sha(body)))
        env = dict(stage='S1',request_id=old1['request_id'],wire_ref=wire,intent_ref=intent,response_ref=response,
                   wire_identity_policy='original-stage-canonical-json-sha256-v1')
        stage_config = dict(synthetic_fixture=False,thinking=False,stages={n:dict(journal_identity=journal) for n in phases})
        capture = dict(schema='omni-original-journal-v1',journal_run_id=journal['run_id'],
            collection_config_ref=put(source/'recorded-config.json',stage_config),
            capture_profile_ref=put(source/'profile.json',profile),
            capture_protocol_ref=pin(BASE/'rollout-capture-contract/capture.py'),read_roots=[str(source)])

        def owner():
            session=business.Session.__new__(business.Session)
            session.mode='replay';session.spec=dict(run_root=str(hot),synthetic=False)
            session.root=hot;session.original=entry;session.collections={}
            session.collection=SimpleNamespace(cfg=dict(output_root=str(hot),readonly_roots=[],
                stages={n:dict(journal=str(hot/'journal'),journal_identity={'run_id':'local','attempt_id':'successor-v1'}) for n in phases}),
                adapter=Adapter(),resolver=None,reader=entry.Reader([hot]))
            session.prepare=lambda sample:dict(prepared=prep)
            session.parse_s=lambda stage,p,r:[dict(status='valid_nonempty',selected_types=['date'])]
            return session

        def bind(session,scope,p=prep,rec=capture,refs=()):
            bind_recorded(session,sample,p,scope,rec,dict(s2_packet_refs=list(refs)),
                          read=pinned,pin=pin,allowed_roots=[str(source)])

        def selection(session,p=prep,activation=act):
            return verified_selection(session,sample,p,{old1['request_id']:env},{'S1':[activation]})

        def reject(action, reason):
            try: action()
            except ValueError as exc: assert reason in str(exc),str(exc)
            else: raise AssertionError('invalid replay accepted')

        local=owner();bind(local,'S2')
        assert selection(local).s2_packets == (s2,)
        switched=dict(act,adapter_id=8)
        reject(lambda:selection(local,activation=switched),'registered policy activation')
        full=owner()
        # P's journal is not read in this seam test; the actual S2 wire is.
        newer=dict(prep,P=sampled(plain('P','shared'),[]))
        ref=put(source/'s2.json',old2)
        bind(full,'system',newer,refs=(ref,))
        assert selection(full,newer).s2_packets == (old2,)
        assert full.collection.cfg['stages']['S1']['journal_identity']['run_id']=='local'
        assert full.collector(sample['sample_id']).cfg['output_root']==str(hot)
        foreign=dict(journal,attempt_id='someone-else')
        rc=put(source/'wrong-config.json',dict(stage_config,stages={n:dict(journal_identity=foreign) for n in phases}))
        bad=owner();bind(bad,'S2',rec=dict(capture,collection_config_ref=rc))
        reject(lambda:selection(bad),'journal run/attempt')
        reject(lambda:bind(owner(),'S2',rec=dict(capture,read_roots=[str(root)])),'outside configured read roots')
        wrong=put(source/'wrong-s2.json',dict(old2,fresh_capture_identity=dict(old2['fresh_capture_identity'],parents=[])))
        bad=owner();bind(bad,'system',newer,refs=(wrong,))
        reject(lambda:selection(bad,newer),'conflicting episode or parents')

        # Use the producer's timed publication boundary and the actual shard
        # reader, not a hand-built repeat of its witness schema.
        for_phase=dict(newer,schema='fixture',binding={},source_proof_ref={},
                       original_audio_ref={},transport_audio_sha256='transport')
        producer=SimpleNamespace(collector=lambda sid:SimpleNamespace(cfg=stage_config),spec=dict(synthetic=False))
        put(source/'BUSINESS.json',dict(synthetic=False))
        draw=dict(draw_index=0,group_id='group-1',record=dict(sample_id=sample['sample_id'],
                  recording_ref_id=sample['reference_id'],split='TRAIN',synthetic_fixture=False))
        capture_input=put(capture_root/'INPUT.json',dict(output_root=str(capture_root),
                         policy={},
                         capture=dict(native_route_evidence=True),sampling=dict(scope='system'),
                         learning_config_ref=put(capture_root/'LEARNING.json',dict(kernel=dict(G=2)))))
        selection_doc=dict(schema='selected-fresh-cohort-v1',synthetic_fixture=False,policy={},
                           version=journal['run_id'],draws=[draw],group_ids=[draw['group_id']])
        selected=put(capture_root/'SELECTED.json',selection_doc)
        prepared_path=capture_root.parent/'PREPARED.json'
        windows=[put(prepared_path,dict(input=capture_input,selected=selected))]
        lookups={scope:capture_route_lookup(scope,windows,[str(capture_root)],read=pinned,pin=pin)
                 for scope in ('S2','D','system')}
        assert all(not find(sample) for find in lookups.values())
        config=pinned(capture_input)
        cycle=dict(config,finite_capture=dict(registration_root=str(hot)))
        window=put(prepared_path,dict(input=put(capture_root/'INPUT.json',cycle),selected=selected))
        reject(lambda:capture_route_lookup('S2',[window],[str(capture_root)],read=pinned,pin=pin,
                                          registration_root=str(hot)),
               'depend on its own registration')
        put(capture_root/'INPUT.json',config)
        put(prepared_path,dict(input=capture_input,selected=selected))
        reject(lambda:capture_route_lookup('S2',windows,[str(hot)],read=pinned,pin=pin),
               'outside configured journal roots')
        def consumed(p,envelope):
            rid=p['request_id']
            return dict(packet=p,reply=dict(native_envelope=envelope,finish_reason='stop'),
                        output=dict(terminal='valid_final'),native_packet_ref=put(source/(rid+'.packet.json'),p))
        s1only=consumed(old1,env)
        def seal(packets,items):
            return seal_native_parents(source,producer,draw,for_phase,packets,items,
                profile_ref=capture['capture_profile_ref'],protocol_ref=capture['capture_protocol_ref'])
        assert seal(dict(S1=[old1]),[dict(s1only,output=dict(terminal='protocol_error'))]) is None
        sp=seal(dict(S1=[old1]),[s1only]); assert sp==seal(dict(S1=[old1]),[s1only])
        assert lookups['S2'](sample)==[sp] and not lookups['D'](sample)
        assert not lookups['S2'](dict(sample,reference_id='different-audio'))
        def intake(proof,scope,*,allowed=source):
            return route_witness(proof,scope,sample,read=pinned,allowed_roots=[str(allowed)])
        _,j,p,observed,route=intake(sp,'S2')
        host=owner()
        # The test has no encoder materialization; it uses the cached original
        # audio identity. Production uses the sealed selected draw for overlays.
        route.pop('selected_draw_ref')
        assert bind_recorded(host,sample,p,'S2',pinned(j),route,read=pinned,pin=pin,
                             allowed_roots=[str(source)])==prep
        assert verified_selection(host,sample,p,observed['S1'],{'S1':[act]}).s2_packets == (s2,)
        reject(lambda:intake(sp,'D'),'does not supply this task')
        reject(lambda:intake(sp,'S2',allowed=hot),'outside registered TRAIN journal roots')
        p_item, s2_item=(consumed(packet,dict(request_id=packet['request_id'],stage=packet['stage']))
                        for packet in (newer['P'],old2))
        ps=seal(dict(P=[newer['P']],S1=[old1],S2=[old2]),[p_item,s1only,s2_item])
        for scope in ('D','system'):
            assert lookups[scope](sample)==[ps]
            _,j,p,observed,route=intake(ps,scope);host=owner();route.pop('selected_draw_ref')
            bind_recorded(host,sample,p,scope,pinned(j),route,read=pinned,pin=pin,allowed_roots=[str(source)])
            assert verified_selection(host,sample,p,observed['S1'],{'S1':[act]}).s2_packets == (old2,)
        foreign=put(capture_root/'SELECTED.json',dict(selection_doc,version='foreign-run'))
        bad_window=[put(prepared_path,dict(input=capture_input,selected=foreign))]
        lookup=capture_route_lookup('system',bad_window,[str(capture_root)],read=pinned,pin=pin)
        reject(lambda:lookup(sample),'does not belong to the registered draw')
        return dict(accepted=['S1 only -> fresh S2 input','S1 -> exact recorded S2 input',
                              'producer S1 prefix -> S2','producer PS2 prefix -> D/system readers',
                              'registered capture window resumes without a new manifest'],
                    rejected=['wrong activation','wrong attempt','foreign root','wrong S2 parent',
                              'protocol-invalid parent','foreign witness scope/root','foreign capture run',
                              'circular capture admission'],
                    source='synthetic journal with original verifier',model_calls=0)


if __name__=='__main__':
    import argparse
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--scratch', type=Path, required=True)
    with TemporaryDirectory(dir=p.parse_args().scratch) as directory:
        print(json.dumps(run(Path(directory).resolve()),allow_nan=False))
