"""Native LangGraph scheduler with SQLite checkpoints and shared SWE tools."""
import copy
import json
from typing import Annotated, NotRequired, TypedDict

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command

from .common import digest, ensure_config, exclusive, read_json, write_json
from .agent_ledger import BudgetExceeded
from .agent_backend import ModelPreflightUnavailable
from .swe_tools import SYSTEM, TOOLS, ApprovalRequired
from .agent_context import CONTEXT_POLICIES, CONTEXT_SETTINGS, _split_exchanges, select_context


def append_messages(left, right):
    return left + right


class State(TypedDict):
    messages: Annotated[list[dict], append_messages]
    done: NotRequired[bool]


def run_langgraph(runtime, backend, decision=None, context_policy='structured_memory', max_steps=30):
    if context_policy not in CONTEXT_POLICIES:
        raise ValueError('Unknown context policy')
    folder = runtime.workspace.directory/'langgraph'
    ensure_config(folder, {'framework': 'langgraph', 'model': backend.model,
        'generation': backend.settings, 'context_tokens': backend.context_tokens,
        'approval_policy': runtime.policy, 'budget': runtime.ledger.config,
        'context_policy': context_policy, 'context_settings': CONTEXT_SETTINGS,
        'max_agent_decisions': max_steps})

    def summarize(history):
        _,groups=_split_exchanges(history)
        old=groups[:-CONTEXT_SETTINGS['recent_exchanges']]
        if not old:
            return None,[]
        summary=''
        events=[]
        for end in range(min(3,len(old)),len(old)+3,3):
            count=min(end,len(old))
            path=folder/'summaries'/f'{count:05}.json'
            chunk=old[max(0,count-3):count]
            prompt={'messages':[{'role':'system','content':
                'Summarize earlier coding-agent execution. Preserve task requirements, edited paths, '
                'failed tests, unresolved questions and exact error facts. Do not invent success. '
                'Return at most 4000 characters.'},
                {'role':'user','content':json.dumps({'previous_summary':summary,'exchanges':chunk},ensure_ascii=False)}]}
            key=digest(prompt)
            if path.exists():
                record=read_json(path)
                if record['key']!=key or ('response' not in record and not record.get('preflight_safe')):
                    raise RuntimeError('Summary checkpoint changed or has uncertain outcome')
                response=record.get('response')
            else:
                write_json(path,{'key':key,'covered_exchanges':count})
                response=None
            if response is None:
                try:
                    response=backend.chat(prompt)
                except ModelPreflightUnavailable:
                    write_json(path,{'key':key,'covered_exchanges':count,'preflight_safe':True})
                    raise
                write_json(path,{'key':key,'covered_exchanges':count,'response':response})
            summary=(response['choices'][0]['message'].get('content') or '')[:CONTEXT_SETTINGS['summary_max_chars']]
            events.append({'summary_file':str(path),'covered_exchanges':count})
            if count==len(old):
                break
        return summary,events

    def model(state):
        decisions=sum(m['role']=='assistant' and 'tool_calls' in m for m in state['messages'])
        if decisions >= max_steps:
            raise BudgetExceeded(f'Agent decision limit {max_steps} exhausted')
        summary,summary_events=summarize(state['messages']) if context_policy=='history_summary' else (None,[])
        messages, compaction = select_context(state['messages'],context_policy,summary=summary)
        compaction+=summary_events
        request = {'messages': messages, 'tools': [
            {'type': 'function', 'function': spec} for spec in TOOLS]}
        path = folder/'model_steps'/f"{len(state['messages']):05}.json"
        key = digest(request)
        if path.exists():
            record = read_json(path)
            if record['key'] != key:
                raise ValueError('Model step changed during resume')
            if 'response' not in record and not record.get('preflight_safe'):
                raise RuntimeError('Previous model outcome uncertain; no automatic resampling')
            response = record.get('response')
        else:
            write_json(path, {'key': key, 'context_policy': context_policy, 'compaction': compaction})
            response = None
        if response is None:
            try:
                response = backend.chat(request)
            except ModelPreflightUnavailable:
                write_json(path, {'key': key, 'context_policy': context_policy,
                                  'compaction': compaction, 'preflight_safe': True})
                raise
            write_json(path, {'key': key, 'response': response, 'context_policy': context_policy, 'compaction': compaction})
        # llama.cpp parses tool-call arguments again when counting the next
        # prompt. Preserve the raw response above, but normalize malformed
        # arguments in checkpoint history so the model can see the tool error.
        message = copy.deepcopy(response['choices'][0]['message'])
        for call in message.get('tool_calls', []):
            function = call.get('function', {})
            raw = function.get('arguments')
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError('Tool arguments must be a JSON object')
            except (json.JSONDecodeError, TypeError, ValueError):
                function['arguments'] = '{"__invalid_tool_arguments__":true}'
        return {'messages': [message]}

    def tool(state):
        calls = state['messages'][-1]['tool_calls']
        if len(calls) > 1:
            result = json.dumps({'returncode': 2, 'error': 'multiple_tool_calls',
                'message': 'Call exactly one tool per decision; retry with one action.'})
            operation = f"langgraph-{len(state['messages']):05}"
            write_json(folder/'tool_errors'/f'{operation}.json',
                       {'tools': [item.get('function', {}).get('name') for item in calls],
                        'result': result})
            return {'messages': [{'role': 'tool', 'tool_call_id': item['id'],
                                  'content': result} for item in calls]}
        call = calls[0]
        function = call['function']
        operation = f"langgraph-{len(state['messages']):05}"
        try:
            args = json.loads(function['arguments'])
            if not isinstance(args, dict):
                raise ValueError('Tool arguments must be a JSON object')
        except (json.JSONDecodeError, TypeError, ValueError) as error:
            result = json.dumps({'returncode': 2, 'error': 'invalid_tool_arguments',
                'message': str(error), 'tool': function['name']}, ensure_ascii=False)
            write_json(folder/'tool_errors'/f'{operation}.json',
                       {'tool': function['name'], 'raw_arguments': function.get('arguments'),
                        'result': result})
            return {'messages': [{'role': 'tool', 'tool_call_id': call['id'], 'content': result}]}
        if args.get('__invalid_tool_arguments__') is True:
            result = json.dumps({'returncode': 2, 'error': 'invalid_tool_arguments',
                'message': 'The model supplied malformed JSON arguments. Retry with one valid JSON object.',
                'tool': function['name']}, ensure_ascii=False)
            write_json(folder/'tool_errors'/f'{operation}.json',
                       {'tool': function['name'], 'raw_response_file': str(folder/'model_steps'),
                        'result': result})
            return {'messages': [{'role': 'tool', 'tool_call_id': call['id'], 'content': result}]}
        if function['name']=='finish':
            result=runtime.invoke('finish',args,operation)
            return {'messages':[{'role':'tool','tool_call_id':call['id'],'content':result}],
                    'done':bool(json.loads(result).get('finished'))}
        try:
            result = runtime.invoke(function['name'], args, operation)
        except ApprovalRequired:
            decision = interrupt({'operation': operation, 'tool': function['name'], 'args': args})
            runtime.decide(**decision)
            result = runtime.invoke(function['name'], args, operation)
        return {'messages': [{'role': 'tool', 'tool_call_id': call['id'], 'content': result}]}

    with exclusive(folder/'.run.lock'), SqliteSaver.from_conn_string(str(folder/'checkpoint.sqlite')) as saver:
        graph = StateGraph(State)
        graph.add_node('model', model)
        graph.add_node('tool', tool)
        graph.add_edge(START, 'model')
        graph.add_conditional_edges('model', lambda state: 'tool' if state['messages'][-1].get('tool_calls') else END)
        graph.add_conditional_edges('tool', lambda state: END if state.get('done') else 'model')
        app = graph.compile(checkpointer=saver)
        config = {'configurable': {'thread_id': 'swe'}, 'recursion_limit': runtime.ledger.config['max_calls']*3+10}
        snapshot = app.get_state(config)
        if snapshot.values and not snapshot.next:
            return {'phase': 'finished', 'messages': snapshot.values['messages']}
        if decision is not None:
            if not snapshot.interrupts:
                raise ValueError('No approval is pending')
            inputs = Command(resume=decision)
        elif snapshot.values:
            if snapshot.interrupts:
                return {'phase': 'tool_pending', 'awaiting_approval': True,
                        'messages': snapshot.values['messages']}
            inputs = None
        else:
            inputs = {'messages': [{'role': 'system', 'content': SYSTEM},
                {'role': 'user', 'content': runtime.workspace.issue['problem_statement']}]}
        app.invoke(inputs, config)
        snapshot = app.get_state(config)
        return {'phase': 'tool_pending' if snapshot.interrupts else 'finished',
                'awaiting_approval': bool(snapshot.interrupts), 'messages': snapshot.values['messages']}
