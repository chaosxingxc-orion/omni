"""Project an ordered TRAIN window from explicitly selected immutable source inputs."""
import argparse
from pathlib import Path

from compile_fresh_generation import release_ref
from package_flow import encode, put
from package_roles import pinned, require_local
from reward_kernel import check


def compile_window(cfg, *, read=pinned, pin=release_ref):
    check(cfg['schema'] == 'omni-native-train-route-window-v1'
          and isinstance(cfg['source'], str) and cfg['source'], 'invalid route window config')
    order = cfg['recording_refs']
    excluded = cfg['excluded_recording_refs']
    check(isinstance(order, list) and order and all(isinstance(r, str) and r for r in order)
          and len(set(order)) == len(order) and isinstance(excluded, list)
          and all(isinstance(r, str) and r for r in excluded) and not set(order).intersection(excluded),
          'TRAIN route selection is empty, duplicated or reserved for evaluation')
    needed = set(order)
    chosen, custody = {}, {}
    inputs = cfg['inputs']
    check(isinstance(inputs, list) and inputs, 'explicit TRAIN selection and audio maps required')
    source_pins = {}
    map_identity = None
    for member in inputs:
        check(set(member) == {'selection_ref', 'recording_map_ref'}, 'invalid TRAIN route input')
        selection, mapping = read(member['selection_ref']), read(member['recording_map_ref'])
        check(selection['schema'] == 'selected-fresh-cohort-v1' and selection['synthetic_fixture'] is False
              and selection['sampling']['split'] == 'TRAIN'
              and selection['group_ids'] == [d['group_id'] for d in selection['draws']],
              'route input is not an original TRAIN selection')
        identity = {k: mapping[k] for k in ('schema', 'population_ref')}
        if map_identity is None:
            map_identity = identity
        check(map_identity == identity, 'TRAIN route inputs name different source populations')
        index = {}
        for row in mapping['records']:
            rid = row['recording_ref_id']
            if rid in needed:
                check(index.setdefault(rid, row) == row, 'conflicting audio custody in one input')
        for draw in selection['draws']:
            row = draw['record']
            rid = row['recording_ref_id']
            if rid not in needed:
                continue
            audio = index.get(rid)
            check(audio is not None and audio['split'] == row['split'] == 'TRAIN'
                  and audio['source_id'] == row['source_id'] and row['synthetic_fixture'] is False
                  and row.get('online_gold_injected', False) is False and row['sample_id'],
                  'TRAIN audio custody or official recording identity differs')
            # The controller resolves its encoder receipt from the original
            # evidence wrapper. A historical response is never a route action.
            record = dict(row, online={'evidence': row.get('online', {}).get('evidence', {})})
            prior = chosen.get(rid)
            if prior:
                check(prior['sample_id'] == record['sample_id'] and prior['source_id'] == record['source_id']
                      and custody[rid]['audio_ref']['sha256'] == audio['audio_ref']['sha256'],
                      'ambiguous TRAIN alias or audio source')
                continue
            chosen[rid], custody[rid], source_pins[rid] = record, audio, member
    check(chosen.keys() == needed and len({r['sample_id'] for r in chosen.values()}) == len(needed),
          'one or more TRAIN recordings lack selected input or have an ambiguous alias')
    root = Path(cfg['output_root'])
    check(root.is_absolute(), 'route window requires a local output directory')
    limit = cfg['storage_budget_bytes']
    require_local(root, limit)

    def seal(name, value):
        nonlocal limit
        limit -= len(encode(value))
        check(limit >= 0, 'route window exceeded its storage budget')
        path = root / name
        put(path, value)
        return pin(path)

    draws = [
        dict(record=chosen[rid], draw_index=i, group_id=f"{cfg['source']}:input:{i}")
        for i, rid in enumerate(order)
    ]
    selection_ref = seal('SELECTION.json', dict(
        schema='selected-fresh-cohort-v1', synthetic_fixture=False, training_ready=False,
        sampling=dict(split='TRAIN'), draws=draws, group_ids=[d['group_id'] for d in draws]))
    audio_ref = seal('RECORDING-MAP.json', dict(
        map_identity, records=[custody[rid] for rid in order]))
    provenance = seal('INPUT-SOURCES.json', dict(
        schema='omni-native-route-input-sources-v1', source=cfg['source'], inputs=source_pins))
    return seal('ROUTE-ROSTER.json', dict(
        schema='omni-native-train-route-roster-v1', split='TRAIN', source=cfg['source'],
        selection_ref=selection_ref, recording_map_ref=audio_ref, input_sources_ref=provenance,
        start=0, end=len(draws)))


if __name__ == '__main__':
    from multimodal_jev.local_config import load_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--site', type=Path, required=True)
    args = parser.parse_args()
    cfg, _ = load_config(args.config, args.site)
    print(compile_window(cfg))
