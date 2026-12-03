import pytest
import json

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


def test_malformed_model_tool_arguments_become_visible_feedback(tmp_path):
    class MalformedThenFinish(RepeatingBackend):
        def chat(self, request):
            self.decisions += 1
            if self.decisions == 1:
                return {'choices':[{'message':{'role':'assistant','content':'',
                    'tool_calls':[{'id':'bad-args','type':'function',
                                   'function':{'name':'list_files','arguments':'{"path":"unterminated'}}]}}]}
            assert request['messages'][-1]['role'] == 'tool'
            assert 'invalid_tool_arguments' in request['messages'][-1]['content']
            normalized = request['messages'][-2]['tool_calls'][0]['function']['arguments']
            assert json.loads(normalized) == {'__invalid_tool_arguments__':True}
            return {'choices':[{'message':{'role':'assistant','content':'I cannot continue.'}}]}

    class NoToolRuntime(Runtime):
        def invoke(self,*args):
            raise AssertionError('Malformed arguments must not reach a tool')

    folder = tmp_path/'malformed'
    backend = MalformedThenFinish()
    state = run_langgraph(NoToolRuntime(folder), backend, context_policy='full_history', max_steps=3)
    assert state['phase'] == 'finished'
    assert backend.decisions == 2
    assert any('invalid_tool_arguments' in message.get('content','')
               for message in state['messages'])
    assert list((folder/'langgraph'/'tool_errors').glob('*.json'))
    raw = next((folder/'langgraph'/'model_steps').glob('*.json')).read_text(encoding='utf-8')
    assert 'unterminated' in raw


def test_multiple_tool_calls_receive_one_error_each(tmp_path):
    class MultipleThenFinish(RepeatingBackend):
        def chat(self, request):
            self.decisions += 1
            if self.decisions == 1:
                calls = [{'id':f'extra-{i}','type':'function',
                          'function':{'name':'list_files','arguments':'{}'}} for i in range(2)]
                return {'choices':[{'message':{'role':'assistant','content':'',
                                              'tool_calls':calls}}]}
            feedback = request['messages'][-2:]
            assert [message['tool_call_id'] for message in feedback] == ['extra-0','extra-1']
            assert all('multiple_tool_calls' in message['content'] for message in feedback)
            return {'choices':[{'message':{'role':'assistant','content':'Done.'}}]}

    class NoToolRuntime(Runtime):
        def invoke(self,*args):
            raise AssertionError('Multiple calls must not be executed')

    state = run_langgraph(NoToolRuntime(tmp_path/'multiple'),MultipleThenFinish(),
                          context_policy='full_history',max_steps=3)
    assert state['phase'] == 'finished'
