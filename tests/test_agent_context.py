import copy
import json

from trainingprogram.agent_context import compact_observations
from trainingprogram.agent_context import pack_history


def test_compaction_preserves_issue_actions_pairs_recent_results_and_full_source():
    messages = [{'role': 'system', 'content': 'instructions'}, {'role': 'user', 'content': 'issue'}]
    for i in range(12):
        messages.extend([
            {'role': 'assistant', 'tool_calls': [{'id': str(i), 'function': {
                'name': 'run_command', 'arguments': '{"command":"pytest"}'}}]},
            {'role': 'tool', 'tool_call_id': str(i), 'content': 'exit=1\n'+'x'*4000+'\nFAILED test_boundary'}])
    original = copy.deepcopy(messages)
    compact, events = compact_observations(messages)
    assert messages == original
    assert compact[:2] == messages[:2]
    assert compact[-8:] == messages[-8:]
    assert len(events) == 8 and compact == compact_observations(messages)[0]
    for i, message in enumerate(compact):
        if message['role'] == 'assistant':
            assert message == messages[i]
        if message['role'] == 'tool':
            assert message['tool_call_id'] == messages[i]['tool_call_id']
            assert message['content'].startswith('exit=1')
            assert message['content'].endswith('FAILED test_boundary')
    assert sum(len(m.get('content', '')) for m in compact) < sum(len(m.get('content', '')) for m in messages)*.6


def test_short_histories_are_unchanged():
    messages = [{'role': 'user', 'content': 'issue'}, {'role': 'tool', 'content': 'ok'}]
    assert compact_observations(messages) == (messages, [])


def test_long_history_keeps_atomic_recent_pairs_and_factual_patch_receipt():
    messages=[{'role':'system','content':'instructions'},{'role':'user','content':'repair issue'}]
    for i in range(100):
        patch=i==0
        args={'path':'source.py','before':'broken','after':'fixed'} if patch else {'command':'pytest'}
        messages.extend([
            {'role':'assistant','tool_calls':[{'id':str(i),'function':{
                'name':'apply_patch' if patch else 'run_command','arguments':json.dumps(args)}}]},
            {'role':'tool','tool_call_id':str(i),'content':json.dumps({
                'returncode':0 if patch else 1,'output':'x'*4000+' FAILED test_case','timeout':False})}])
    original=copy.deepcopy(messages)
    packed,events=pack_history(messages)
    assert messages==original
    assert packed[:2]==messages[:2] and packed[-8:]==messages[-8:]
    assert len(packed)==11
    memory=json.loads(packed[2]['content'])
    assert memory['successful_patch_paths']==['source.py']
    assert len(memory['last_receipts'])==8
    assert all(r['returncode']==1 for r in memory['last_receipts'])
    assert all(r['output_tail'].endswith('FAILED test_case') for r in memory['last_receipts'])
    assert events[0]['archived_end']==194
    assert len(json.dumps(packed))<len(json.dumps(messages))*.1
    assert pack_history(messages)==(packed,events)
