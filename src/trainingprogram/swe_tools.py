"""Identical tool and approval semantics for all framework schedulers."""
import hashlib
import json
import shlex
import time

from .agent_ledger import ApprovalStore, BudgetExceeded
from .common import digest, read_json, write_json, safe_name


class ApprovalRequired(BaseException):
    """A control-flow pause, not an error to be returned to the model."""


AGENT_OUTPUT_CHARS = 4000


def bounded_output(raw):
    """Bound what the model sees; the operation journal keeps the full output."""
    raw = dict(raw)
    output = raw.get('output')
    if isinstance(output, str) and len(output) > AGENT_OUTPUT_CHARS:
        raw['output'] = output[:AGENT_OUTPUT_CHARS]
        raw['truncated'] = True
        raw['truncated_note'] = f'Agent-facing output limited to {AGENT_OUTPUT_CHARS} characters'
    return raw


def schema(name, description, fields):
    return dict(name=name, description=description, parameters=dict(type='object',
        properties={k: {'type':'string','description':v} for k,v in fields.items()}, required=list(fields)))


TOOLS = [
    schema('list_files','List repository tracked files.',{}),
    schema('read_file','Read a UTF-8 repository file.',{'path':'Relative repository path'}),
    schema('read_file_range','Read up to 120 numbered source lines.',
           {'path':'Relative repository path','start_line':'First 1-based line','end_line':'Last inclusive line'}),
    schema('search_code','Find a literal string in tracked files.',{'query':'Literal text'}),
    schema('discover_tests','Find the repository test runner and module names.',{}),
    schema('apply_patch','Replace exactly one occurrence in an existing file.',
           {'path':'Relative path','before':'Exact unique existing text','after':'Replacement text'}),
    schema('run_command','Run a shell command or repository tests in the isolated repository.',
           {'command':'Shell command; activate the repository test environment when needed'}),
    schema('finish','Finish after verifying changes; provide a factual summary.',
           {'summary':'Changes and tests actually run'}),
]
SYSTEM = '''Repair the provided repository issue using the tools. Inspect code, make a minimal
source fix, and run relevant existing tests. Do not change tests to force a pass.
Do not commit, rewrite Git history, or inspect external solutions. The repository
starts at the issue's base revision. Use one tool call per model response.
When finished, explain the patch and tests actually run. Do not claim unrun tests passed.
The shell runs offline in the task container, not on the host. The repository is /testbed.
Tool failures are evidence to diagnose, not permission to fabricate success.
Use read_file_range after search_code; a whole-file read may be truncated.
Call discover_tests before tests. Once relevant tests pass, finish promptly.
Do not edit repository tests to force a pass.'''


class ToolRuntime:
    def __init__(self, workspace, ledger, approval_policy='interactive'):
        if approval_policy not in {'interactive','fixed_policy'}:
            raise ValueError('Unknown approval policy')
        self.workspace, self.ledger = workspace, ledger
        self.policy = approval_policy
        self.approvals = ApprovalStore(workspace.directory/'control')

    def decide(self, sequence, decision, reviewer, feedback=''):
        return self.approvals.decide(sequence, decision, reviewer, feedback, self.workspace.fingerprint())

    def invoke(self, name, args, operation):
        safe_name(operation)
        spec = next((s for s in TOOLS if s['name']==name), None)
        if spec is None or set(args)!=set(spec['parameters']['required']) or any(not isinstance(v,str) for v in args.values()):
            return json.dumps({'ok':False,'error':'Invalid tool or arguments'})
        path=self.workspace.directory/'control/operations'/(operation+'.json')
        key=digest({'name':name,'args':args})
        if path.exists():
            record=read_json(path)
            if record['key']!=key: raise ValueError('Tool operation changed during resume')
            if record.get('result') is not None: return record['result']
        else:
            record={'key':key,'name':name,'args':args}
        started=time.monotonic()
        if self.ledger.remaining_seconds()<=0: raise BudgetExceeded('Tool execution time exhausted')
        if name=='read_file':
            previous_reads=(self.workspace.directory/'control/operations').glob('*.json')
            if any((item:=read_json(p)).get('name')=='read_file' and
                   item.get('args',{}).get('path')==args['path'] and
                   item.get('result') is not None for p in previous_reads):
                return json.dumps({'ok':False,'error':'Whole file already read; use search_code and read_file_range'})
        if name=='apply_patch' and (args['path'].replace('\\','/').startswith('tests/') or
                                     '/tests/' in '/'+args['path'].replace('\\','/')):
            return json.dumps({'ok':False,'error':'Editing repository tests is prohibited'})
        if name=='run_command':
            discoveries=(self.workspace.directory/'control/operations').glob('*.json')
            if not any((item:=read_json(p)).get('name')=='discover_tests' and
                       json.loads(item.get('result','{}')).get('returncode')==0 for p in discoveries):
                return json.dumps({'ok':False,'error':'Call discover_tests before run_command'})
        if name=='finish':
            if not args['summary'].strip():
                return json.dumps({'ok':False,'error':'Empty finish summary'})
            result=json.dumps({'ok':True,'finished':True,'summary':args['summary']},ensure_ascii=False)
            record['result']=result;write_json(path,record)
            return result
        if name=='apply_patch' and 'prepared' not in record:
            source=self.workspace.call('read_file',{'path':args['path']},operation+'-read')
            if source['returncode'] or source.get('truncated'):
                return json.dumps({'ok':False,'error':'Cannot prepare patch: read failed or was truncated; use a bounded shell edit'})
            content=json.loads(source['output'])
            record['prepared']={**args,'expected_sha256':hashlib.sha256(content.encode()).hexdigest()}
            write_json(path,record)
        if name in {'apply_patch','run_command'}:
            if 'approval' not in record:
                approval=self.approvals.request({'name':name,'args':args},self.workspace.fingerprint())
                record['approval']=approval['sequence']
                write_json(path,record)
            approval_path=self.approvals.directory/'approvals'/f"{record['approval']:05}.json"
            if not approval_path.exists():
                if self.policy=='interactive':
                    self.ledger.record_tool_time(time.monotonic()-started)
                    raise ApprovalRequired()
                self.decide(record['approval'],'approve','fixed_policy')
            approval=read_json(approval_path)
            if approval['decision']!='approve':
                result=json.dumps({'ok':False,'error':'Action not approved','feedback':approval['feedback']})
                record['result']=result; write_json(path,record)
                return result
            if approval['workspace_fingerprint']!=self.workspace.fingerprint():
                # A completed workspace operation is replay-safe and may have changed
                # files before this controller persisted its own final result.
                journal=self.workspace.directory/'operations'/(operation+'.json')
                if not journal.exists(): raise ValueError('Workspace changed after approval')
        if name=='list_files': tool,values='shell',{'command':'git ls-files | head -n 500'}
        elif name=='search_code': tool,values='shell',{'command':'git grep -n -F -- '+shlex.quote(args['query'])+' | head -n 100'}
        elif name=='run_command': tool,values='shell',args
        elif name=='apply_patch': tool,values='apply_patch',record['prepared']
        else: tool,values=name,args
        if 'timeout' not in record:
            record['timeout']=max(.1,min(60,self.ledger.remaining_seconds()))
            write_json(path,record)
        try:
            raw=self.workspace.call(tool,values,operation,timeout=record['timeout'])
            result=json.dumps(bounded_output(raw),ensure_ascii=False)
        finally:
            self.ledger.record_tool_time(time.monotonic()-started)
        record['result']=result
        write_json(path,record)
        return result
