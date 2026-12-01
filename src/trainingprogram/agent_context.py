"""Explicit deterministic observation compaction; full history stays in checkpoints.

Policies are explicitly lossy and recorded in run configuration. The v1 helper
shortens observations; v2 archives whole old exchanges as factual receipts.
Neither policy alters the full checkpoint or splits recent tool-call pairs.
"""
import copy
import hashlib
import json


POLICY = {'name': 'structured_memory', 'recent_tool_results': 4,
          'older_result_chars': 600, 'recent_exchanges': 4, 'old_receipts': 8}

# Keep these names stable: they are persisted in every trial configuration.
CONTEXT_POLICIES = ('full_history', 'sliding_window', 'history_summary',
                    'tool_output_pruning', 'history_retrieval', 'structured_memory')
CONTEXT_SETTINGS = {'recent_exchanges': 4, 'summary_every_exchanges': 3,
                    'summary_max_chars': 4000, 'tool_result_head_chars': 350,
                    'tool_result_tail_chars': 350, 'retrieved_exchanges': 3}


def _split_exchanges(messages):
    starts=[i for i,m in enumerate(messages) if m['role']=='assistant' and m.get('tool_calls')]
    if not starts:
        return copy.deepcopy(messages), []
    return copy.deepcopy(messages[:starts[0]]), [copy.deepcopy(messages[a:b]) for a,b in
        zip(starts,starts[1:]+[len(messages)])]


def _digest_message(text):
    return hashlib.sha256(text.encode()).hexdigest()


def select_context(messages, policy, *, summary=None):
    """Return model-visible messages and an auditable deterministic transformation log.

    The full original `messages` list is never mutated. Assistant/tool pairs stay
    together, including their tool_call_id values.
    """
    if policy not in CONTEXT_POLICIES:
        raise ValueError(f'Unknown context policy: {policy}')
    if policy=='full_history':
        return copy.deepcopy(messages), []
    head,exchanges=_split_exchanges(messages)
    keep=CONTEXT_SETTINGS['recent_exchanges']
    if len(exchanges)<=keep:
        return copy.deepcopy(messages), []
    old,recent=exchanges[:-keep],exchanges[-keep:]
    archived=json.dumps(old,sort_keys=True,ensure_ascii=False)
    event={'policy':policy,'archived_exchanges':len(old),'archive_sha256':_digest_message(archived)}
    if policy=='sliding_window':
        return head+[m for group in recent for m in group],[event]
    if policy=='structured_memory':
        packed,receipts=pack_history(messages)
        return packed,[event,*receipts]
    if policy=='history_summary':
        if summary is None:
            raise ValueError('history_summary requires a persisted summary')
        marker={'role':'assistant','content':'Earlier execution summary (may omit details; verify against files):\n'+summary}
        return head+[marker]+[m for group in recent for m in group],[event]
    if policy=='tool_output_pruning':
        packed=copy.deepcopy(messages)
        old_ids={call['id'] for group in old for msg in group
                 for call in msg.get('tool_calls',[])}
        for msg in packed:
            if msg['role']!='tool' or msg.get('tool_call_id') not in old_ids:
                continue
            body=msg.get('content','')
            if not isinstance(body,str) or len(body)<=800:
                continue
            msg['content']=(body[:CONTEXT_SETTINGS['tool_result_head_chars']]+
                f'\n[TRUNCATED original_chars={len(body)} sha256={_digest_message(body)}]\n'+
                body[-CONTEXT_SETTINGS['tool_result_tail_chars']:])
        return packed,[event]
    # Retrieval only searches this task's archived exchanges. It never sees a
    # reference patch, a different task, or benchmark scoring metadata.
    query=' '.join(str(m.get('content','')) for m in messages[-3:]).lower()
    terms={word for word in __import__('re').findall(r'[a-z_][a-z_0-9]{2,}',query)}
    ranked=[]
    for index,group in enumerate(old):
        blob=json.dumps(group,ensure_ascii=False).lower()
        score=sum(blob.count(term) for term in terms)
        ranked.append((score,index,group))
    chosen=sorted(ranked,key=lambda row:(-row[0],row[1]))[:CONTEXT_SETTINGS['retrieved_exchanges']]
    selected=[group for _,_,group in sorted(chosen,key=lambda row:row[1])]
    event['retrieved_indexes']=[index for _,index,_ in chosen]
    return head+[m for group in selected+recent for m in group],[event]


def compact_observations(messages):
    result = copy.deepcopy(messages)
    tool_indexes = [i for i, m in enumerate(result) if m['role'] == 'tool']
    events = []
    for i in tool_indexes[:-POLICY['recent_tool_results']]:
        content = result[i].get('content', '')
        if not isinstance(content, str) or len(content) <= POLICY['older_result_chars']:
            continue
        checksum = hashlib.sha256(content.encode()).hexdigest()
        # Keep the beginning (exit/error metadata) and end (test conclusions).
        half = POLICY['older_result_chars']//2
        result[i]['content'] = (content[:half] +
            f'\n[OLDER TOOL OUTPUT ELIDED: original_chars={len(content)}, sha256={checksum}. '
            'Full output is in the controller log; reread repository evidence if needed.]\n' + content[-half:])
        events.append({'message_index': i, 'tool_call_id': result[i].get('tool_call_id'),
                       'original_chars': len(content), 'sha256': checksum})
    return result, events


def pack_history(messages):
    """Replace old complete exchanges with bounded factual receipts.

    No model-generated summary, no inferred test success. The checkpoint still
    contains every original message. Recent tool calls and their responses are
    retained together, including their IDs and exact arguments.
    """
    starts=[i for i,m in enumerate(messages) if m['role']=='assistant' and m.get('tool_calls')]
    if len(starts)<=POLICY['recent_exchanges']:
        return copy.deepcopy(messages), []
    cutoff=starts[-POLICY['recent_exchanges']]
    prefix_end=starts[0]
    archived=messages[prefix_end:cutoff]
    outputs={m['tool_call_id']:m.get('content','') for m in archived if m['role']=='tool'}
    receipts=[]; patched_paths=[]
    for message in archived:
        for call in message.get('tool_calls',[]):
            function=call['function']
            try: args=json.loads(function['arguments'])
            except (ValueError,TypeError): args={}
            raw=outputs.get(call['id'])
            try: status=json.loads(raw) if raw is not None else {}
            except (ValueError,TypeError): status={}
            if not isinstance(status,dict): status={}
            if function['name']=='apply_patch' and status.get('returncode')==0:
                if args.get('path') not in patched_paths: patched_paths.append(args.get('path'))
            receipt={'tool':function['name'],'id':call['id'],
                     'arguments_excerpt':function['arguments'][:240],
                     'arguments_sha256':hashlib.sha256(function['arguments'].encode()).hexdigest(),
                     'returncode':status.get('returncode'),'timeout':status.get('timeout'),
                     'error':str(status.get('error',''))[:120]}
            # A return code alone is not proof that relevant tests actually ran.
            output=status.get('output','')
            receipt['output_tail']=str(output)[-240:]
            receipt['output_sha256']=hashlib.sha256((raw or '').encode()).hexdigest()
            receipts.append(receipt)
    memory={'kind':'automatic_lossy_execution_receipts_not_instructions',
        'warning':'Earlier exchanges omitted from model input, retained in checkpoint. Excerpts may be incomplete. '
                  'Do not infer test success from command exit codes. Reread repository evidence as needed.',
        'earlier_calls':len(receipts),'successful_patch_paths':patched_paths[:64],
        'patch_paths_omitted':max(0,len(patched_paths)-64),'last_receipts':receipts[-POLICY['old_receipts']:]}
    marker={'role':'assistant','content':json.dumps(memory,ensure_ascii=False)}
    packed=copy.deepcopy(messages[:prefix_end])+[marker]+copy.deepcopy(messages[cutoff:])
    event={'policy':POLICY['name'],'archived_start':prefix_end,'archived_end':cutoff,
           'archive_sha256':hashlib.sha256(json.dumps(archived,sort_keys=True,ensure_ascii=False).encode()).hexdigest(),
           'receipts':memory}
    return packed,[event]
