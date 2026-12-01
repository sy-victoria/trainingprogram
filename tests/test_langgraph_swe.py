import json

from trainingprogram.agent_ledger import AgentLedger
from trainingprogram.langgraph_swe import run_langgraph
from trainingprogram.swe_tools import ApprovalRequired


class Backend:
    model = 'fixture'
    settings = {'temperature': 0, 'seed': 2026, 'max_tokens': 100}
    context_tokens = 8192
    calls = 0

    def chat(self, request):
        self.calls += 1
        if self.calls == 1:
            message = {'role': 'assistant', 'content': '', 'tool_calls': [
                {'id': 'call1', 'type': 'function', 'function': {
                    'name': 'run_command', 'arguments': '{"command":"pytest"}'}}]}
        else:
            assert 'fixture-tests-passed' in json.dumps(request)
            message = {'role': 'assistant', 'content': 'Finished'}
        return {'choices': [{'message': message}]}


class Runtime:
    policy = 'interactive'

    def __init__(self, path, approved=False):
        self.workspace = type('Workspace', (), {'directory': path,
            'issue': {'problem_statement': 'Run tests'}})()
        self.ledger = AgentLedger(path/'accounting', dict(max_calls=5,
            max_total_tokens=1000, max_active_seconds=60))
        self.approved = approved
        self.operations = []

    def decide(self, **decision):
        assert decision == dict(sequence=1, decision='approve', reviewer='assistant')
        self.approved = True

    def invoke(self, name, args, operation):
        assert name == 'run_command' and args == {'command': 'pytest'}
        if not self.approved:
            raise ApprovalRequired()
        self.operations.append(operation)
        return 'fixture-tests-passed'


def test_native_checkpoint_approval_and_resume(tmp_path):
    backend = Backend()
    runtime = Runtime(tmp_path)
    assert run_langgraph(runtime, backend)['awaiting_approval']
    assert backend.calls == 1 and runtime.operations == []
    restored = Runtime(tmp_path)
    assert run_langgraph(restored, backend)['awaiting_approval']
    assert backend.calls == 1
    result = run_langgraph(restored, backend, dict(sequence=1, decision='approve', reviewer='assistant'))
    assert result['phase'] == 'finished' and backend.calls == 2
    assert restored.operations == ['langgraph-00003']
    assert run_langgraph(restored, backend)['phase'] == 'finished'
    assert backend.calls == 2 and len(restored.operations) == 1
