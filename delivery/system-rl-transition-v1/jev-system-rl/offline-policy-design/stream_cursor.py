"""Per-generation package cursor paired with the original optimizer checkpoint."""
from collections import Counter

from finite_groups import identity
from reward_kernel import check


def package_schedule(settings, world, *, direct_pg):
    """Resolve one package and optimizer cadence for registration and consumption."""
    packaging, consume = settings['packaging'], settings['consume']
    release = packaging['packages_per_policy_release']
    every = consume['recovery_checkpoint_every_packages']
    per_step = consume.get('packages_per_optimizer_step', 1)
    check(all(type(n) is int and n > 0 for n in (release, every, per_step))
          and every <= release and release % per_step == 0 and every % per_step == 0
          and (per_step == 1 or direct_pg),
          'optimizer steps must align with recovery and policy release boundaries')
    micro = consume.get('recording_micro_batch_size')
    width = packaging.get('distinct_recordings_per_full_package')
    if 'recording_micro_batch_size' in consume:
        check(direct_pg and type(micro) is int and micro > 0 and type(world) is int and world > 0,
              'fixed recording batches require direct PG and positive recording/device counts')
        calculated = micro * world
        check('distinct_recordings_per_full_package' not in packaging
              or type(width) is int and width == calculated,
              'package recording count must equal recording micro batch times device count')
        width = calculated
    return release, every, per_step, width


class StreamCursor:
    def __init__(self,flow,settings,*,tail,clock=None):
        self.flow=flow
        if 'settings_digest' in flow.g:
            check(identity(settings)==flow.g['settings_digest'],'producer and consumer package settings differ')
        fixed = 'recording_micro_batch_size' in settings['consume']
        self.release, self.every, self.packages_per_step, per_package = package_schedule(
            settings, flow.g.get('actor_geometry', {}).get('world'),
            direct_pg=flow.g.get('supply')=='teacher_forced')
        self.size=len(flow.g['slots'])
        check(type(tail) is bool
              and (self.size==self.release or tail and self.size<self.release),'invalid package/release cadence')
        self.recordings_per_package = per_package if fixed else None
        self.recordings_per_step = None
        from recording_dispatch import dispatch_settings, validate_mix
        dispatch=dispatch_settings(settings['packaging'])
        check((dispatch is not None)==('recording_mix' in flow.g) and (dispatch is None or fixed),
              'generation recording dispatch differs from settings')
        if fixed:
            check(self.size%self.packages_per_step==0,
                  'fixed recording batches require complete direct PG macro batches')
            self.recordings_per_step = per_package * self.packages_per_step
            refs=flow.g['official_recording_refs']
            quotas = settings['packaging'].get('recordings_per_node_per_package',
                                              flow.g.get('recordings_per_node_per_package'))
            early=settings['packaging'].get('first_error')
            check(early==flow.g.get('first_error'),'generation early-stop rule changed')
            if dispatch and not early:
                mixes=flow.g['recording_mix']
                debt=dict(flow.g['recording_debt_before'])
                check(quotas==flow.g['recording_targets'] and set(quotas)==set(debt)
                      and all(type(v) is int for v in debt.values())
                      and (flow.g.get('predecessor') or not any(debt.values()))
                      and sum(debt.values())==0 and len(mixes)==self.size,
                      'mixed generation differs from registered targets')
            for start in range(0,self.size,self.packages_per_step):
                seen=set()
                for ordinal,slot in enumerate(flow.g['slots'][start:start+self.packages_per_step],start):
                    if early:
                        scoped={(m['node'],m['recording']) for m in slot}
                        actual=Counter(n for n,_ in scoped)
                        check(len(scoped)==per_package and actual.keys()<=set(flow.g['nodes'])
                              and len(flow.g['recording_mix'])==self.size and
                              flow.g['recording_mix'][ordinal]=={n:actual[n] for n in flow.g['nodes']},
                              'first-error package does not match its actual recording roster')
                    elif dispatch:
                        validate_mix(slot,quotas,mixes[ordinal])
                        for node in quotas:
                            debt[node]+=quotas[node]-mixes[ordinal][node]
                    elif quotas is not None:
                        scoped = {(m['node'], m['recording']) for m in slot}
                        check(Counter(node for node, _ in scoped) == quotas and len(scoped) == per_package,
                              'fixed recording package differs from the configured node quotas')
                    samples={m['recording'] for m in slot}
                    check(samples <= refs.keys(), 'fixed macro batch is missing an official recording identity')
                    official={refs[s] for s in samples}
                    check(all(isinstance(ref,str) and ref.strip() for ref in official)
                          and len(samples)==len(official)==per_package and not seen&official,
                          'fixed macro batch has duplicate or missing official TRAIN recordings')
                    seen.update(official)
            if dispatch and not early:
                check(debt==flow.g['recording_debt_after'],'mixed generation debt differs from contents')
        parent=flow.g.get('predecessor')
        self.offset=0 if parent is None else parent['successful_optimizer_steps']
        self.first=0 if parent is None else parent['next_sequence']
        check(all(type(n) is int and n>=0 for n in (self.offset,self.first)),'invalid predecessor clock')
        self.state=dict(generation=flow.key,through=-1,successful_optimizer_steps=self.offset,
                        package_chain=identity([]) if parent is None else parent['package_chain'])
        if clock is not None:
            check(set(clock)==set(self.state) and clock['generation']==flow.key and type(clock['through']) is int
                  and -1<=clock['through']<self.size and type(clock['successful_optimizer_steps']) is int
                  and ((clock['through']+1)%self.packages_per_step==0 or clock['through']+1==self.size)
                  and self.offset<=clock['successful_optimizer_steps']<=
                      self.offset+(clock['through']+self.packages_per_step)//self.packages_per_step,
                  'wrong recovery clock')
            self.state=dict(clock)

    def next_ordinals(self):
        start=self.state['through']+1
        return range(start,min(start+self.packages_per_step,self.size))

    def advance(self,manifest,updated):
        return self.advance_batch([manifest],updated)

    def advance_batch(self,manifests,updated):
        ordinals=self.next_ordinals()
        check(len(ordinals)>0 and len(manifests)==len(ordinals),'incomplete optimizer macro batch')
        check(type(updated) is bool,'missing optimizer result')
        chain=self.state['package_chain']
        for n, manifest in zip(ordinals,manifests,strict=True):
            self.flow._check_manifest(manifest,n)
            chain=identity([chain,identity(manifest)])
        self.state=dict(self.state,through=n,successful_optimizer_steps=self.state['successful_optimizer_steps']+int(updated),
                        package_chain=chain)
        return (n+1)%self.every==0 or n+1==self.size

    def verify_prefix(self,archive):
        from package_flow import read
        chain=self.flow.g.get('predecessor',{}).get('package_chain',identity([]))
        for n in range(self.state['through']+1):
            m=read(self.flow.index(archive,'ready',n))
            self.flow._check_manifest(m,n)
            chain=identity([chain,identity(m)])
        check(chain==self.state['package_chain'],'checkpoint and archived package prefix differ')
