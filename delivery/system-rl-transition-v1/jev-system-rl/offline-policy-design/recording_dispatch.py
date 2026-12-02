"""Mix admitted official recordings under a single registration owner."""
from collections import Counter
import os
from pathlib import Path

from finite_groups import identity
from package_flow import encode, syncdir, temporary
from reward_kernel import check


def dispatch_settings(packaging):
    config = packaging.get('ready_dispatch')
    if config is not None:
        check(isinstance(config, dict) and set(config) == {'lookahead_packages', 'feedback_interval_seconds'}
              and type(config['lookahead_packages']) is int and config['lookahead_packages'] > 0
              and type(config['feedback_interval_seconds']) in (int, float)
              and 0 < config['feedback_interval_seconds'] < float('inf'), 'invalid ready dispatch settings')
    return config


def feedback_path(plan):
    return Path(plan['output_root']) / ('TRAIN-DEMAND-' + identity(plan) + '.json')


def send_feedback(path, value, *, authorize=None):
    # Advisory only. Registration, cursors and trainable contents remain immutable.
    check(path == path.resolve(), 'redirected TRAIN demand')
    with temporary(path.parent) as (tmp, file):
        file.write(encode(value))
        file.flush()
        os.fsync(file.fileno())
        if authorize:
            authorize(tmp)
        os.replace(tmp, path)
        syncdir(path.parent)


def mix_package(streams, cursors, quotas, adjudicate, cached, *, debt, anchor, scan_limit,
                used, excluded_recordings, notify, first_error_width=None):
    selected = {n: [] for n in quotas}
    counts = {n: Counter() for n in quotas}
    exhausted, held = {}, {}
    excluded = set(excluded_recordings)
    after = cursors
    width = first_error_width or sum(quotas.values())
    remaining_scan = dict.fromkeys(quotas, scan_limit)
    left = width

    # Probe immutable material first. Only invoke the materializer when the
    # currently available inventory cannot close this package.
    for cache_pass in ([True, False] if cached is not None else [False]):
        available = {n for n in quotas if n not in held}
        while left and available:
            need = {n: quotas[n] + debt[n] - len(selected[n]) for n in available}
            node = max(sorted(need), key=lambda n: (need[n], quotas[n]))
            # Take a fair share, then lend spare places to any eligible node.
            count = min(left, max(1, need[node]))
            if first_error_width:
                node=min(available,key=lambda n:(after[n]['shard'],after[n]['offset'],len(selected[n]),n))
                count=1
            if remaining_scan[node] <= 0 and not after[node]['deferred']:
                available.remove(node)
                continue
            start = after[node]
            budget = remaining_scan[node]
            if cache_pass:
                # Keep a bounded speculative prefix for a slow node. Old
                # deferred positions can still be retried without new draws.
                budget = min(budget,max(0,scan_limit-len(start['deferred'])))
            part = streams.reserve(after, {node: count}, cached if cache_pass else adjudicate,
                                  anchor=anchor, scan_limit=budget, used=used,
                                  excluded_recordings=excluded, cached_only=cache_pass)
            after = part['after']
            chosen = part['selected'][node]
            selected[node].extend(chosen)
            for row in chosen:
                pos = row['offset']
                excluded.add(streams.item(node,pos['shard'],pos['offset'])['sample']['reference_id'])
            counts[node].update(part['counts'][node])
            # Deferred positions do not advance the underlying scan watermark.
            end = after[node]
            shards = streams.dataset['shards']
            advanced = end['offset'] - start['offset'] + sum(
                shards[i]['count'] for i in range(start['shard'],end['shard']))
            remaining_scan[node] -= advanced
            held.update(part['held'])
            exhausted[node] = part['exhausted'][node]
            left -= len(chosen)
            observed=sum(part['counts'][node].get(status,0) for status in
                         ('admitted','no_signal','unreachable','missing_label'))
            if (first_error_width and observed and remaining_scan[node]==0
                    and not exhausted[node] and node not in held and not after[node]['deferred']):
                # A complete scan of known rows may contain no errors. Keep
                # scanning TRAIN; the scan width is not a minimum error rate.
                remaining_scan[node]=scan_limit
            elif len(chosen) < count or exhausted[node]:
                available.remove(node)
            notify(selected, counts)
    body = dict(schema='omni-mixed-train-reservation-v1', anchor=anchor, before=cursors, after=after,
                quotas=quotas, selected=selected, counts={n:dict(c) for n,c in counts.items()},
                held=held, exhausted={n:streams.end(n,after[n]) for n in quotas},
                debt_before=dict(debt),
                debt_after=dict.fromkeys(quotas,0) if first_error_width else {n:debt[n]+quotas[n]-len(selected[n]) for n in quotas})
    return dict(body, digest=identity(body))


def validate_mix(slot, quotas, actual):
    composition = Counter(node for node, _ in {(m['node'],m['recording']) for m in slot})
    check(set(composition) <= set(quotas) and sum(composition.values()) == sum(quotas.values())
          and actual == {n:composition[n] for n in quotas},
          'mixed package differs from its registered recording composition')
