"""Bind a preselected official TRAIN panel to closed openJiuwen D inputs."""
import argparse
import hashlib
from pathlib import Path

from compile_fresh_generation import release_ref
from package_flow import put
from package_roles import pinned
from reward_kernel import check


def compile_inputs(cfg, *, read=pinned, pin=release_ref):
    check(cfg['schema']=='omni-d-boundary-inputs-v1', 'invalid D boundary input config')
    panel = read(cfg['selection_ref'])
    order = panel['recording_refs']
    check(panel['schema']=='omni-native-pg-task-selection-v1' and panel['scope']=='D'
          and panel['split']=='TRAIN' and panel['version'] and order and len(set(order))==len(order)
          and set(order)==set(cfg['episode_by_recording']), 'invalid independent D TRAIN selection')
    for ref in cfg['excluded_recordings_refs']:
        check(not set(order)&set(read(ref)['recording_refs']), 'D panel overlaps a fitted or reserved recording')
    inventory = read(cfg['inventory_ref'])
    root = Path(inventory['cohort_root'])
    check(inventory['closed'] is True and root.is_absolute() and root==root.resolve()
          and cfg['inventory_ref']==pin(root/'GENERATION-INVENTORY.json'),
          'D panel requires a sealed capture inventory')

    def member(rel):
        ref = inventory['files'][str(rel)]
        location = root/rel
        check(location.is_relative_to(root) and location==location.resolve()
              and Path(ref['path'])==location, 'frozen D evidence redirected')
        return ref

    capture = read(member(Path('INPUT.json')))
    consumer = read(member(Path('CONSUMER.json')))
    recording_map = read(consumer['recording_map_ref'])
    selected_ref = member(Path('SELECTED.json'))
    selected = read(selected_ref)
    closed = read(inventory['generation_closed_ref'])
    check(inventory['generation_closed_ref']==member(Path('GENERATION-CLOSED.json'))
          and closed['selected_cohort_ref']==selected_ref
          and closed['groups']==selected['group_ids']==[d['group_id'] for d in selected['draws']]
          and capture['capture'].get('native_route_evidence') is True
          and not capture['capture'].get('native_boundary_scope')
          and selected['schema']=='selected-fresh-cohort-v1' and selected['synthetic_fixture'] is False,
          'D panel requires a closed TRAIN workflow outside the adoption panels')
    draws = {d['record']['recording_ref_id']:d for d in selected['draws']}
    check(len(draws)==len(selected['draws']) and set(order)<=draws.keys(),
          'independent D TRAIN selection is missing or duplicated')
    output = Path(cfg['output_root'])
    check(output.is_absolute() and output==output.resolve() and not output.is_relative_to(root),
          'write D bindings into a separate local hot root')
    refs = {}
    configs_by_dir = {}
    for name in inventory['files']:
        candidate = Path(name)
        if candidate.parent.name=='d-config':
            configs_by_dir.setdefault(candidate.parent,[]).append(candidate)
    for rid in order:
        draw = draws[rid]
        record, replica = draw['record'], cfg['episode_by_recording'][rid]
        check(record['split']=='TRAIN' and record['synthetic_fixture'] is False
              and type(replica) is int and replica>=0, 'invalid D boundary TRAIN episode')
        episode = Path('groups')/str(draw['draw_index'])/('episode-'+str(replica))
        source = read(member(episode/'NATIVE-ROUTE-PS2.json'))
        generated = read(member(episode/'GENERATED.json'))
        sid = record['sample_id']
        check(read(member(episode/'NATIVE-ROUTE-DRAW.json'))==draw
              and generated['episode_id']==draw['group_id']+':e'+str(replica)
              and generated['replicate']==replica and generated['synthetic'] is False
              and source['schema']=='omni-native-parent-witness-v1' and source['split']=='TRAIN'
              and source['sample_id']==sid and source['reference_id']==rid,
              'frozen D prefix belongs to a different episode')
        decisions = [item for item in generated['calls'] if item['packet']['stage']=='D']
        check(len(decisions)==1, 'selected episode did not reach D')
        decision, = decisions
        packet = decision['packet']
        packet_ref = member(episode/(packet['request_id']+'.packet.json'))
        check(decision['native_packet_ref']==packet_ref and read(packet_ref)==packet
              and packet['sample_id']==sid
              and packet['fresh_capture_identity']['parents']==
                  [Path(ref['path']).name.removesuffix('.packet.json')
                   for n in ('P','S1','S2') for ref in source['packets'][n]],
              'D packet was not emitted by this frozen prefix')
        key = hashlib.sha256(sid.encode()).hexdigest()
        business = episode/'business'
        prepared = member(business/'prepared'/(key+'.json'))
        configs = configs_by_dir.get(business/'d-config',())
        check(len(configs)==1, 'selected episode does not seal exactly one D runtime')
        d_config = member(configs[0])
        configured_closure = read(d_config)['collection_pin']
        rel = Path(configured_closure['path']).relative_to(root)
        check(rel.parent in (business/'samples'/key/'terminal',business/'samples'/key/'closed')
              and rel.name=='COMPLETE.json' and configured_closure==member(rel)
              and configs[0].stem==configured_closure['sha256'],
              'D runtime references a different closed prefix')
        closure = configured_closure
        collection = member(episode/'NATIVE-ROUTE-COLLECTION.json')
        prepared_data = read(prepared)
        check(all(prepared_data[k]==v for k,v in source['prepared'].items()),
              'closed D preparation differs from the witnessed prefix')
        path = output/'inputs'/(key+'.json')
        put(path,dict(schema='omni-frozen-native-d-input-v1',prepared_ref=prepared,closure_ref=closure,
                      collection_ref=collection,d_config_ref=d_config,packet_ref=packet_ref))
        refs[rid] = pin(path)
    selection = output/'SELECTION.json'
    subset = [draws[rid] for rid in order]
    put(selection,dict(selected,draws=subset,group_ids=[d['group_id'] for d in subset]))
    audio_rows = [r for r in recording_map['records'] if r['recording_ref_id'] in refs]
    check(len(audio_rows)==len(refs)==len({r['recording_ref_id'] for r in audio_rows}),
          'frozen window is missing unique audio custody for the D panel')
    audio = output/'RECORDING-MAP.json'
    put(audio,dict(recording_map,records=audio_rows))
    roster = output/'ROUTE-ROSTER.json'
    put(roster,dict(schema='omni-native-train-route-roster-v1',split='TRAIN',
                    source=cfg['source'],selection_ref=pin(selection),start=0,end=len(subset),native_d_inputs=refs,
                    recording_map_ref=pin(audio)))
    return pin(roster)


if __name__=='__main__':
    from multimodal_jev.local_config import load_config
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--job',type=Path,required=True)
    parser.add_argument('--site',type=Path,required=True)
    args = parser.parse_args()
    spec,_ = load_config(args.job,args.site)
    print(compile_inputs(spec))
