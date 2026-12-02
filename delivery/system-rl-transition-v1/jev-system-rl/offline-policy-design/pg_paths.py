"""Check that finite system events are mutually exclusive joint decisions."""

from reward_kernel import check


NODES = ('P', 'S1', 'S2', 'D')


def disjoint_paths(events, factors):
    """Check the action tree before using absolute joint mass.

    The producer must still verify the actual original harness evidence and
    the completeness of each route. This check prevents double counting even
    when the resulting total probability would happen to be less than one.
    """
    parts = [event['factors'] for event in events]
    check(parts and factors and all(isinstance(part, list) and part
          and all(type(j) is int and 0<=j<len(factors) for j in part)
          and len(set(part))==len(part) for part in parts)
          and len({tuple(part) for part in parts})==len(parts)
          and {j for part in parts for j in part}==set(range(len(factors))),
          'missing or repeated system action factor')
    trie = {}
    identities = set()
    for i, f in enumerate(factors):
        parents = f['parents']
        check(f['node'] in NODES and isinstance(f['site'], str) and f['site']
              and isinstance(parents, list) and all(type(j) is int and 0<=j<i for j in parents)
              and len(parents)==len(set(parents)), 'invalid conditional action address')
        upstream = {factors[j]['node'] for j in parents}
        check((f['node'] in ('P','S1') and not upstream)
              or (f['node']=='S2' and upstream=={'S1'})
              or (f['node']=='D' and upstream in ({'P','S1'},{'P','S1','S2'})),
              'conditional action violates the Omni decision DAG')
        key = (f['node'], f['site'], f['prompt'], tuple(parents), tuple(f['tokens']))
        check(key not in identities, 'duplicate conditional action factor')
        identities.add(key)
    for event in events:
        part = event['factors']
        history = set()
        sites = set()
        branch = trie
        last = -1
        for j in part:
            f = factors[j]
            node = f['node']
            order = NODES.index(node)
            check('terminal' not in branch and last<=order and set(f['parents'])<=history
                  and (node, f['site']) not in sites, 'overlapping leaf or noncausal route')
            step = (node, f['site'], f['prompt'], tuple(f['parents']))
            check(branch.setdefault('next',step)==step,
                  'alternative branches do not begin at the same conditional decision')
            options = branch.setdefault('actions',{})
            token_event = tuple(f['tokens'])
            # Normally complete EOS/horizon events are already prefix-free.
            # Recheck the actual token sequences here, not just factor indices.
            for sibling in options:
                check(sibling==token_event or sibling[:len(token_event)]!=token_event
                      and token_event[:len(sibling)]!=sibling, 'overlapping token events')
            branch = options.setdefault(token_event,{})
            if node=='D':
                check(set(f['parents'])==history,'D lacks exact upstream route')
            history.add(j)
            sites.add((node,f['site']))
            last = order
        check(not branch, 'one terminal is an ancestor of another')
        nodes = [factors[j]['node'] for j in part]
        terminal = event['terminal']
        check((terminal=='native_d' and nodes.count('P')==nodes.count('D')==1 and 'S1' in nodes)
              or (terminal=='proved_unreachable' and 'D' not in nodes and event['reward']==0),
              'system event has no supported terminal')
        check(isinstance(event['terminal_identity'], str) and len(event['terminal_identity'])==64
              and all(c in '0123456789abcdef' for c in event['terminal_identity']),
              'system event lacks immutable terminal evidence')
        branch['terminal'] = True
