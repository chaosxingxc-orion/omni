"""Per-generation package cursor paired with the original optimizer checkpoint."""
from finite_groups import identity
from reward_kernel import check


class StreamCursor:
    def __init__(self,flow,settings,*,tail,clock=None):
        self.flow=flow
        if 'settings_digest' in flow.g:
            check(identity(settings)==flow.g['settings_digest'],'producer and consumer package settings differ')
        self.release=settings['packaging']['packages_per_policy_release']
        self.every=settings['consume']['recovery_checkpoint_every_packages']
        self.size=len(flow.g['slots'])
        check(all(type(n) is int and n>0 for n in (self.every,self.release))
              and self.every<=self.release and type(tail) is bool
              and (self.size==self.release or tail and self.size<self.release),'invalid package/release cadence')
        parent=flow.g.get('predecessor')
        self.offset=0 if parent is None else parent['successful_optimizer_steps']
        self.first=0 if parent is None else parent['next_sequence']
        check(all(type(n) is int and n>=0 for n in (self.offset,self.first)),'invalid predecessor clock')
        self.state=dict(generation=flow.key,through=-1,successful_optimizer_steps=self.offset,
                        package_chain=identity([]) if parent is None else parent['package_chain'])
        if clock is not None:
            check(set(clock)==set(self.state) and clock['generation']==flow.key and type(clock['through']) is int
                  and -1<=clock['through']<self.size and type(clock['successful_optimizer_steps']) is int
                  and self.offset<=clock['successful_optimizer_steps']<=self.offset+clock['through']+1,'wrong recovery clock')
            self.state=dict(clock)

    def advance(self,manifest,updated):
        n=self.state['through']+1
        self.flow._check_manifest(manifest,n)
        check(type(updated) is bool,'missing optimizer result')
        self.state=dict(self.state,through=n,successful_optimizer_steps=self.state['successful_optimizer_steps']+int(updated),
                        package_chain=identity([self.state['package_chain'],identity(manifest)]))
        return (n+1)%self.every==0 or n+1==self.size

    def verify_prefix(self,archive):
        from package_flow import read
        chain=self.flow.g.get('predecessor',{}).get('package_chain',identity([]))
        for n in range(self.state['through']+1):
            m=read(self.flow.index(archive,'ready',n))
            self.flow._check_manifest(m,n)
            chain=identity([chain,identity(m)])
        check(chain==self.state['package_chain'],'checkpoint and archived package prefix differ')
