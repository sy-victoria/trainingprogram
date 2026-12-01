import copy
import json

import pytest

from trainingprogram.agent_context import CONTEXT_POLICIES, select_context


def test_six_policies_keep_task_and_atomic_tool_pairs():
    messages=[{'role':'system','content':'rules'},{'role':'user','content':'repair source'}]
    for index in range(9):
        messages.extend([{'role':'assistant','tool_calls':[{'id':str(index),'function':
            {'name':'read_file','arguments':json.dumps({'path':f'source{index}.py'})}}]},
            {'role':'tool','tool_call_id':str(index),'content':'source failure '*100}])
    original=copy.deepcopy(messages)
    assert len(CONTEXT_POLICIES)==6
    for policy in CONTEXT_POLICIES:
        result,events=select_context(messages,policy,summary='source7 needs repair')
        assert result[:2]==messages[:2]
        assert messages==original
        calls=[call['id'] for m in result for call in m.get('tool_calls',[])]
        outputs=[m['tool_call_id'] for m in result if m['role']=='tool']
        assert calls==outputs
        assert result[-2:]==messages[-2:]
        if policy!='full_history':
            assert events
    with pytest.raises(ValueError,match='summary'):
        select_context(messages,'history_summary')
