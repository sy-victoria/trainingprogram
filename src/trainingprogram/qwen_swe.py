"""Qwen-Agent's native FnCallAgent loop with application-level durable state."""
import json
import os

from .common import exclusive, read_json, write_json, ensure_config
from .swe_tools import TOOLS, SYSTEM, ApprovalRequired


def run_qwen(runtime, backend, gateway, decision=None):
    # Set before importing the native loop; its default 20 must not silently
    # reduce the shared call budget of the full framework comparison.
    os.environ['QWEN_AGENT_MAX_LLM_CALL_PER_RUN']=str(runtime.ledger.config['max_calls'])
    from qwen_agent.agents.fncall_agent import FnCallAgent
    import qwen_agent.agents.fncall_agent as native
    from qwen_agent.llm.schema import Message
    from qwen_agent.tools.base import BaseTool
    native.MAX_LLM_CALL_PER_RUN=runtime.ledger.config['max_calls']

    folder=runtime.workspace.directory/'qwen'
    state_path=folder/'state.json'
    config={'framework':'qwen-agent','model':backend.model,'generation':backend.settings,
            'context_tokens':backend.context_tokens,'approval_policy':runtime.policy,
            'budget':runtime.ledger.config}
    ensure_config(folder,config)

    class RegisteredTool(BaseTool):
        def __init__(self,spec):
            self.name=spec['name']; self.description=spec['description']; self.parameters=spec['parameters']
            super().__init__()
        def call(self,params,**kwargs):
            raise RuntimeError('Dispatch must pass through durable native _call_tool hook')

    def save(state): write_json(state_path,state)
    def execute_pending(state):
        pending=state['pending']
        result=runtime.invoke(pending['name'],pending['args'],pending['operation'])
        state['messages'].append({'role':'function','name':pending['name'],'content':result,
                                  'extra':{'function_id':pending['function_id']}})
        state.update(phase='ready',pending=None)
        save(state)
        return result

    class DurableQwen(FnCallAgent):
        def _call_llm(self,messages,functions=None,stream=True,extra_generate_cfg=None):
            state=read_json(state_path)
            state.update(phase='model_pending',messages=[m.model_dump(exclude_none=True) for m in messages])
            save(state)
            last=[]
            for output in super()._call_llm(messages,functions,True,extra_generate_cfg): last=output
            actions=[]
            for msg in last:
                used,name,args,_=self._detect_tool(msg)
                if used: actions.append((msg,name,json.loads(args) if isinstance(args,str) else args))
            if len(actions)>1:
                state.update(phase='protocol_error',error='Multiple tool calls violate one-action protocol')
                save(state)
                raise ValueError(state['error'])
            state['messages'] += [m.model_dump(exclude_none=True) for m in last]
            if actions:
                msg,name,args=actions[0]
                state['operations']+=1
                state.update(phase='tool_pending',pending={'name':name,'args':args,
                    'operation':f"qwen-{state['operations']:05}", 'function_id':msg.extra.get('function_id','1')})
            else:
                state.update(phase='finished',pending=None)
            save(state)
            yield last

        def _call_tool(self,tool_name,tool_args='{}',**kwargs):
            return execute_pending(read_json(state_path))

    with exclusive(folder/'.run.lock'):
        if not state_path.exists():
            save({'phase':'ready','operations':0,'pending':None,'messages':[
                {'role':'system','content':SYSTEM},
                {'role':'user','content':runtime.workspace.issue['problem_statement']}]})
        state=read_json(state_path)
        if state['phase'] in {'model_pending','protocol_error'}:
            raise RuntimeError('Previous model outcome is uncertain or invalid; no automatic resampling')
        if state['phase']=='finished': return state
        if decision:
            runtime.decide(**decision)
        try:
            if state['phase']=='tool_pending': execute_pending(state)
            messages=[Message(**m) for m in read_json(state_path)['messages']]
            agent=DurableQwen(function_list=[RegisteredTool(s) for s in TOOLS],system_message='',
                llm={'model':backend.model,'model_server':gateway['base_url'],'api_key':gateway['api_key'],
                     'generate_cfg':{'temperature':backend.settings['temperature'],'max_tokens':backend.settings['max_tokens'],
                                     'max_input_tokens':0,'max_retries':0,'use_raw_api':True}})
            # Qwen's SDK factory otherwise creates an OpenAI client with its own
            # retries even when Qwen's outer retry count is zero.
            from openai import OpenAI
            sdk=OpenAI(base_url=gateway['base_url'],api_key=gateway['api_key'],max_retries=0)
            agent.llm._chat_complete_create=sdk.chat.completions.create
            # Call native public entry with an empty system_message to avoid
            # prepending duplicate instructions when restoring persisted messages.
            try:
                for _ in agent.run(messages=messages,seed=backend.settings['seed']): pass
            finally:
                sdk.close()
        except ApprovalRequired:
            state=read_json(state_path)
            state['awaiting_approval']=True
            save(state)
            return state
        state=read_json(state_path)
        state['awaiting_approval']=False
        save(state)
        return state
