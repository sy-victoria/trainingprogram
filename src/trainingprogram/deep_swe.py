"""Native Deep Agents repair loop, with an explicit controlled-ACI profile.

The profile uses the same repository tools as the other frameworks. Nested
delegation and automatic context compression are disabled and recorded, rather
than allowing unaccounted model calls or a second virtual repository.
"""
import json
from typing import Any

from deepagents import create_deep_agent
from deepagents.profiles import HarnessProfile, GeneralPurposeSubagentProfile, register_harness_profile
from langchain.agents.middleware import AgentMiddleware, TodoListMiddleware
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, ToolMessage, convert_to_openai_messages
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import StructuredTool
from langchain_core.utils.function_calling import convert_to_openai_tool
from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.types import interrupt, Command
from pydantic import Field

from .common import digest, ensure_config, exclusive, read_json, write_json
from .swe_tools import SYSTEM, TOOLS, ApprovalRequired


class CountedModel(BaseChatModel):
    model_name: str = 'trainingprogram:controlled-swe'
    transport: Any = Field(exclude=True)
    directory: Any = Field(exclude=True)

    @property
    def _llm_type(self):
        return 'trainingprogram'

    def bind_tools(self, tools, **kwargs):
        return self.bind(tools=[convert_to_openai_tool(t) for t in tools], **kwargs)

    def _generate(self, messages, stop=None, run_manager=None, **kwargs):
        request = {'messages': convert_to_openai_messages(messages)}
        if kwargs.get('tools'):
            request['tools'] = kwargs['tools']
        if stop:
            request['stop'] = stop
        key = digest(request)
        path = self.directory/'model_steps'/(key+'.json')
        # Checkpoint replay recovers the recorded response. A request without a
        # durable response remains uncertain and may not be sampled again.
        with exclusive(self.directory/'model_steps'/(key+'.lock')):
            if path.exists():
                record = read_json(path)
                if 'response' not in record:
                    raise RuntimeError('Previous model outcome uncertain; no automatic resampling')
                response = record['response']
            else:
                write_json(path, {'request': request})
                response = self.transport.chat(request)
                write_json(path, {'request': request, 'response': response})
        raw = response['choices'][0]['message']
        calls = raw.get('tool_calls', [])
        if len(calls) > 1:
            raise ValueError('Multiple tool calls violate one-action protocol')
        message = AIMessage(content=raw.get('content') or '', tool_calls=[
            {'name': c['function']['name'], 'args': json.loads(c['function']['arguments']),
             'id': c['id'], 'type': 'tool_call'} for c in calls])
        return ChatResult(generations=[ChatGeneration(message=message)])


def run_deep(runtime, backend, decision=None):
    folder = runtime.workspace.directory/'deepagents'
    ensure_config(folder, {'framework': 'deepagents', 'model': backend.model,
        'generation': backend.settings, 'context_tokens': backend.context_tokens,
        'approval_policy': runtime.policy, 'budget': runtime.ledger.config,
        'profile': 'controlled_aci', 'delegation': False, 'automatic_summarization': False,
        'planning': True})

    class RepositoryMiddleware(AgentMiddleware):
        # Supported named-slot replacement: don't expose a disconnected virtual
        # filesystem alongside the real benchmark repository.
        name = 'FilesystemMiddleware'

        def __init__(self):
            def unreachable(**kwargs):
                raise RuntimeError('Repository calls must pass through the durable dispatch hook')
            self.tools = [StructuredTool(name=s['name'], description=s['description'],
                args_schema=s['parameters'], func=unreachable) for s in TOOLS]

        def wrap_tool_call(self, request, handler):
            call = request.tool_call
            if call['name'] not in {s['name'] for s in TOOLS}:
                return handler(request)
            operation = 'deep-'+digest(call)[:24]
            try:
                result = runtime.invoke(call['name'], call['args'], operation)
            except ApprovalRequired:
                choice = interrupt({'operation': operation, 'tool': call['name'], 'args': call['args']})
                runtime.decide(**choice)
                result = runtime.invoke(call['name'], call['args'], operation)
            return ToolMessage(content=result, tool_call_id=call['id'], name=call['name'])

    register_harness_profile('trainingprogram:controlled-swe', HarnessProfile(
        general_purpose_subagent=GeneralPurposeSubagentProfile(enabled=False),
        excluded_middleware=frozenset({'SummarizationMiddleware'})))
    with exclusive(folder/'.run.lock'), SqliteSaver.from_conn_string(str(folder/'checkpoint.sqlite')) as saver:
        model = CountedModel(transport=backend, directory=folder)
        app = create_deep_agent(model=model, system_prompt=SYSTEM,
            middleware=[RepositoryMiddleware(), TodoListMiddleware()], checkpointer=saver)
        config = {'configurable': {'thread_id': 'swe'},
                  'recursion_limit': runtime.ledger.config['max_calls']*10+50}
        snapshot = app.get_state(config)
        if snapshot.values and not snapshot.next:
            return {'phase': 'finished'}
        if decision is not None:
            if not snapshot.interrupts:
                raise ValueError('No approval is pending')
            inputs = Command(resume=decision)
        elif snapshot.values:
            if snapshot.interrupts:
                return {'phase': 'tool_pending', 'awaiting_approval': True}
            inputs = None
        else:
            inputs = {'messages': [{'role': 'user', 'content': runtime.workspace.issue['problem_statement']}]}
        app.invoke(inputs, config)
        snapshot = app.get_state(config)
        return {'phase': 'tool_pending' if snapshot.interrupts else 'finished',
                'awaiting_approval': bool(snapshot.interrupts)}
