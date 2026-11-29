"""Seal complete native draw groups in roster order without waiting for other packages."""
from pathlib import Path

from finite_groups import identity,pack_groups
from package_flow import Flow, read
from package_inputs import training_state
from reward_kernel import check


def bind_capture_generation(g, bindings):
    """A serving digest alone does not say which capture produced the packets."""
    if g.get('purpose')=='historical_offline_diagnostic':
        return
    check(g.get('purpose')=='fresh_generation' and 'source_inventory_sha256' not in g,
          'only a registered fresh run can use the archive delivery path')
    sources=g.get('capture_sources',{})
    check(type(sources) is dict and set(sources)=={b['source'] for b in bindings.values()},
          'wrong capture roster')
    for b in bindings.values():
        source=sources[b['source']]
        check(set(source)=={'run_id','boot_id','endpoint_witness'} and
              all(isinstance(v,str) and v for v in source.values()) and
              source['endpoint_witness']==b['endpoint_witness'],'unregistered capture session')


def source_binding(packet, annotation):
    # A mining ID is stable across resampling; the physical group ID is allocated by capture.
    return dict(split=packet['fresh_capture_identity']['split'], recording_ref=annotation['recording_ref_id'],
                annotation=annotation['source_record_sha256'], node=packet['stage'],
                branch=packet['branch'], original_wire=packet['original_packet']['wire_sha256'],
                parents=packet['fresh_capture_identity']['parents'])


class NativeProducer:
    """Created once by the CPU package owner, outside the dispatch loop."""
    def __init__(self, flow, bindings, roots, profile, objective, processor):
        self.flow=flow
        self.bindings=bindings
        self.roots={k:Path(v) for k,v in roots.items()}
        self.profile=profile
        self.objective=objective
        self.processor=processor
        check(flow.g['source_digest']==identity(bindings) and
              flow.g['contract']==identity([objective,profile]),'producer contract changed')
        bind_capture_generation(flow.g,bindings)
        self.geometry=flow.g['actor_geometry']
        expected={s['group'] for slot in flow.g['slots'] for s in slot}
        check(set(bindings)==expected,'missing or unexpected native draw')
        seen=set()
        for slot in flow.g['slots']:
            for member in slot:
                item=bindings[member['group']]
                draw=item['draw_index']
                address=(item['source'],draw)
                check(item['source'] in self.roots and type(draw) is int and draw>=0 and address not in seen
                      and item['binding']['split']=='TRAIN' and item['binding']['node']==member.get('node',flow.g['scope'])
                      and type(item['replicates']) is int and item['replicates']>0,
                      'invalid native source address')
                seen.add(address)

    def seal_if_ready(self, hot, ordinal):
        slot=self.flow.slot(ordinal)
        sealed=self.flow.index(hot,'sealed',ordinal)
        if sealed.exists():
            manifest=read(sealed)
            self.flow._check_manifest(manifest,ordinal)
            check((hot/'payload'/manifest['content']).stat().st_size==manifest['bytes'],'sealed blob unavailable')
            return manifest
        selected=[]
        for member in slot:
            binding=self.bindings[member['group']]
            path=self.roots[binding['source']]/'groups'/str(binding['draw_index'])/'GENERATED.json'
            if not path.is_file():
                return None
            selected.append((member,binding,path))
        def states():
            from cohort_capture import labels_for
            assets={};lengths=[]
            for member,binding,path in selected:
                group=read(path)
                check(group['group_id']==member['group'] and group['query_draw_id']==binding['query_draw_id']
                      and group['policy']['runtime_evidence_ref']['sha256']==binding['endpoint_witness'],
                      'wrong draw or serving policy witness')
                node=binding['binding']['node']
                for ep in group['episodes']:
                    call,=ep['calls']
                    check(source_binding(call['packet'],call['annotation'])==binding['binding'],
                          'native draw differs from the mined input')
                    if self.flow.g.get('purpose')=='fresh_generation':
                        session=self.flow.g['capture_sources'][binding['source']]
                        validate_packet_session(session,call['packet']['fresh_capture_identity'])
                if node=='S2':
                    # Source manifest carries the admitted original S1 fold and its reply.
                    from curriculum import fold_gate
                    parent=binding['parent_fold']
                    check(binding['binding']['parents']==[parent['request_id']]
                          and fold_gate(parent['gold'],parent['selected'],parent['allowed'])
                          and binding['binding']['branch'] in parent['selected'],'ineligible S1 parent')
                def labels(ep,call):
                    return (call['annotation'] if node=='P' else labels_for(node,call['online'],call['annotation']))
                state=training_state(group,node,self.profile,self.objective,self.flow.g['anchor'],
                                     *self.processor,labels,assets,expected_replicates=binding['replicates'])
                prompt=len(state['model_input']['prompt_ids'])
                lengths.append([prompt+len(e['tokens']) for e in state['events']])
                yield state
            # Flow.seal exhausts this iterator before installing the object/manifest.
            pack_groups(lengths,self.geometry)
        return self.flow.seal(hot,ordinal,states(),fence=self.flow.g['fence'])


def validate_packet_session(session, meta):
    check(all(meta[k]==session[k] for k in ('run_id','boot_id')),
          'packet belongs to another capture session')
