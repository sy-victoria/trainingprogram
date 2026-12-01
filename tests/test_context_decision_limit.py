import pytest

from trainingprogram.agent_context import CONTEXT_POLICIES
from trainingprogram.agent_ledger import AgentLedger, BudgetExceeded
from trainingprogram.langgraph_swe import run_langgraph
from trainingprogram.agent_backend import ModelPreflightUnavailable


class RepeatingBackend:
    model='fixture'
    settings={'seed':2026,'temperature':0.2,'max_tokens':64}
    context_tokens=16384

    def __init__(self):
        self.decisions=0
        self.summaries=0

    def chat(self, request):
        if 'tools' not in request:
            self.summaries+=1
            return {'choices':[{'message':{'role':'assistant','content':'Earlier file list only.'}}]}
        self.decisions+=1
        call={'id':f'call-{self.decisions}','type':'function',
              'function':{'name':'list_files','arguments':'{}'}}
        return {'choices':[{'message':{'role':'assistant','content':'',
                                      'tool_calls':[call]}}]}


class Runtime:
    policy='fixed_policy'

    def __init__(self,path):
        self.workspace=type('Workspace',(),{'directory':path,
            'issue':{'problem_statement':'Repair the repository bug'}})()
        self.ledger=AgentLedger(path/'accounting',dict(max_calls=60,
            max_total_tokens=120000,max_active_seconds=1800))

    def invoke(self,name,args,operation):
        assert name=='list_files' and args=={}
        return '{"returncode":0,"output":"source.py"}'


@pytest.mark.parametrize('policy',CONTEXT_POLICIES)
def test_identical_agent_decision_limit_with_summary_overhead(tmp_path,policy):
    backend=RepeatingBackend()
    runtime=Runtime(tmp_path/policy)
    with pytest.raises(BudgetExceeded,match='decision limit'):
        run_langgraph(runtime,backend,context_policy=policy,max_steps=6)
    assert backend.decisions==6
    assert backend.summaries>0 if policy=='history_summary' else backend.summaries==0


def test_preflight_connection_loss_can_resume_without_uncertain_resample(tmp_path):
    class Interrupted(RepeatingBackend):
        failed=False

        def chat(self, request):
            if not self.failed:
                self.failed=True
                raise ModelPreflightUnavailable('model identity endpoint disconnected')
            return super().chat(request)

    backend=Interrupted()
    runtime=Runtime(tmp_path/'recover')
    with pytest.raises(ModelPreflightUnavailable):
        run_langgraph(runtime,backend,max_steps=1)
    assert backend.decisions==0
    with pytest.raises(BudgetExceeded,match='decision limit'):
        run_langgraph(runtime,backend,max_steps=1)
    assert backend.decisions==1
