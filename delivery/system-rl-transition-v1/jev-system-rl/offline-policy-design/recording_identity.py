"""Resolve the official TRAIN recording identity independently of sample aliases."""
from finite_groups import identity
from reward_kernel import check


def add_recording_ref(refs, sample_id, recording_ref):
    check(isinstance(recording_ref, str) and recording_ref.strip()
          and refs.setdefault(sample_id, recording_ref) == recording_ref,
          'missing or conflicting official TRAIN recording identity')


def official_recording_refs(generation, read, *, bindings=None, index_mirrors=None):
    members = [member for slot in generation['slots'] for member in slot]
    samples = {member['recording'] for member in members}
    refs = generation.get('official_recording_refs')
    if refs is None:
        # Old immutable registrations preserve the authoritative candidate index
        # via SOURCE-BINDINGS. A mirror must match the original file byte for byte.
        check(isinstance(bindings, dict) and identity(bindings) == generation['source_digest']
              and set(bindings) == {member['group'] for member in members},
              'legacy TRAIN generation requires its original source bindings')
        refs, indexes = {}, {}
        for member in members:
            ref = bindings[member['group']]['source_ref']
            key = ref['sha256']
            if key not in indexes:
                local = (index_mirrors or {}).get(key, ref)
                check(all(local[k] == ref[k] for k in ('bytes', 'sha256')),
                      'TRAIN index mirror changed immutable bytes')
                indexes[key] = read(local)
            index = indexes[key]
            check(index['schema'] == 'omni-native-train-candidate-index-v1'
                  and index['split'] == 'TRAIN' and index['disposition'] == 'admitted'
                  and index['recording'] == member['recording'] and index['scope'] == member['node']
                  and index['environment'] == generation['environment_digest']
                  and index['upstream'] == generation['upstream_vector_digest'],
                  'TRAIN index does not bind this fitted slot')
            add_recording_ref(refs, member['recording'], index['source_reference'])
    check(isinstance(refs, dict) and refs.keys() == samples
          and all(isinstance(ref, str) and ref.strip() for ref in refs.values()),
          'incomplete official TRAIN recording map')
    return refs


def fit_recording_refs(generation, evidence, read):
    binding_ref = evidence.get('fit_source_bindings_ref')
    bindings = read(binding_ref) if binding_ref and 'official_recording_refs' not in generation else None
    return set(official_recording_refs(
        generation, read, bindings=bindings,
        index_mirrors=evidence.get('fit_source_index_mirrors')).values())


def validate_terminal_roster(roster, read, *, expected_generation=None, fit_refs=None):
    evidence = roster.get('fit_identity', {})
    generation_ref = evidence.get('generation_ref')
    check(generation_ref is not None, 'terminal roster has no fitted TRAIN identity')
    if expected_generation is not None:
        check(generation_ref == expected_generation, 'terminal roster belongs to another fit')
    if fit_refs is None:
        generation = read(generation_ref)
        check(generation.get('supply') == 'teacher_forced', 'invalid terminal fit generation')
        fit_refs = fit_recording_refs(generation, evidence, read)
    check(not fit_refs.intersection(roster['recordings']),
          'terminal roster overlaps fitted official TRAIN recordings')
    return generation_ref
