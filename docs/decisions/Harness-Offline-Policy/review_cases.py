"""CPU counterexamples for the design review; no model, broker, storage or job access."""
from itertools import permutations
from pathlib import Path
import json
import math

from policy_bounds import bounds, target


def prefetched_order(arrivals, capacity, reserve):
    """Notifications are durably registered even if payload-prefetch capacity is full."""
    pending, slots, used = [], set(), []
    for arrived in arrivals:
        pending.append(arrived)
        while True:
            head = len(used) + 1
            pending = list(dict.fromkeys(i for i in pending if i >= head and i not in slots))
            if head in pending and len(slots) < capacity:
                slots.add(head)
                pending.remove(head)
            while pending and len(slots) < capacity - int(reserve and head not in slots):
                slots.add(pending.pop(0))
            if head not in slots:
                break
            slots.remove(head)
            used.append(head)
    return used


def kl(q, p):
    return math.fsum(a * math.log(a / b) for a, b in zip(q, p) if a)


def run():
    root = Path(__file__).resolve().parent
    cfg = json.loads((root / 'objective.example.json').read_text())
    flow = json.loads((root / 'producer-consumer.example.json').read_text())
    cap = flow['consume']['prefetch_packages']
    assert cap >= 1
    # Four logical packages; redeliver every event. Small finite model, not the runtime.
    orders = list(permutations(range(1, 5)))
    stalls = 0
    for order in orders:
        events = [i for i in order for _ in range(2)]
        stalls += len(prefetched_order(events, cap, False)) != 4
        assert prefetched_order(events, cap, True) == [1, 2, 3, 4]
    # Time units are arbitrary. Independent single-server stages with deterministic service.
    produce = archive = consume = 0
    for _ in range(8):
        produce += 3
        archive = max(archive, produce) + 2
        consume = max(consume, archive) + 4
    barrier = archive + 8 * 4
    assert (consume, barrier) == (37, 58)
    old = [.5, .5]
    q = target(old, [1., 0.], cfg['proposal']['temperature'])
    budget = cfg['proposal']['max_kl_per_input_coarse_events']
    if not math.isfinite(budget) or budget < 0:
        raise ValueError('invalid configured KL budget')
    raw_kl = kl(q, old)
    # Convex backoff is feasible, not asserted to be the optimum of the capped problem.
    weight = 1.
    while kl([a + weight * (b - a) for a, b in zip(old, q)], old) > budget:
        weight /= 2
    mixed = [a + weight * (b - a) for a, b in zip(old, q)]
    assert mixed[0] > old[0] and kl(mixed, old) <= budget
    residual_case = ([.5, .49, .01], [.5, .01, .49])
    full_kl = kl(residual_case[1], residual_case[0])
    assert kl([.5, .5], [.5, .5]) == 0 and full_kl > 1.
    # Equal weights per recording vs per branch and hard/easy sampling vs target population.
    train = .8 * .05 + .2 * (-.02)
    population = .2 * .05 + .8 * (-.02)
    recording, branch = (.01 - .06) / 2, (10 * .01 - .06) / 11
    assert population < 0 < train and recording < 0 < branch
    assert target([1., 0.], [0., 1.], .5) == [1., 0.]
    # Two conditionally independent parallel calls: the joint target can be correlated.
    diagonals = target([.25] * 4, [1., 0., 0., 1.], .5)
    a, b = diagonals[2] + diagonals[3], diagonals[1] + diagonals[3]
    projected_success = a*b + (1-a)*(1-b)
    assert math.isclose(projected_success, .5) and diagonals[0]+diagonals[3] > .88
    panel = json.loads((root / 's2-steps19-23.json').read_text())
    n = sum(w['inputs'] for w in panel)
    def avg(key):
        return math.fsum(w[key] * w['inputs'] for w in panel) / n
    ideal, mass = avg('ideal_known_gain_mean'), avg('mass_mean')
    lower = ideal - (1 - mass)
    assert lower < 0 and bounds([.8], [.8], [1.], [1.])[0] < 0
    return {'kind': 'finite_design_examples_not_runtime_measurements',
            'orders': len(orders), 'prefetch_capacity': cap, 'unreserved_stalls': stalls,
            'example_stream_time': consume, 'example_generation_barrier_time': barrier,
            'reserved_stalls': 0, 'uncapped_proposal_kl': raw_kl, 'example_kl_cap': budget,
            'backoff_weight': weight, 'backoff_kl': kl(mixed, old),
            'same_coarse_distribution_full_kl': full_kl,
            'joint_target_success': diagonals[0] + diagonals[3],
            'best_product_forward_kl_projection_success': projected_success,
            'sample_mix_delta': train, 'natural_mix_delta': population,
            'per_recording_delta': recording, 'per_branch_delta': branch,
            'historical_inputs': n, 'historical_replies': sum(w['receipts'] for w in panel),
            'historical_ties': n - sum(w['reward_groups']['mixed'] for w in panel),
            'historical_all_zero': sum(w['reward_groups']['0.0'] for w in panel),
            'historical_known_mass': mass, 'historical_ideal_known_delta': ideal,
            'historical_ideal_worst_case_lower': lower}


if __name__ == '__main__':
    print(json.dumps(run(), indent=2, allow_nan=False))
