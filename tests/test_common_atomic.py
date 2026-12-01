import json

from trainingprogram import common


def test_atomic_json_retries_transient_windows_rename_lock(tmp_path, monkeypatch):
    target = tmp_path / 'state.json'
    target.write_text('{"old": true}', encoding='utf-8')
    replace = common.os.replace
    attempts = []

    def intermittent(src, dst):
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError('transient file lock')
        return replace(src, dst)

    monkeypatch.setattr(common.os, 'replace', intermittent)
    monkeypatch.setattr(common.os, 'name', 'nt')
    monkeypatch.setattr(common.time, 'sleep', lambda _: None)
    common.write_json(target, {'new': True})
    assert json.loads(target.read_text(encoding='utf-8')) == {'new': True}
    assert len(attempts) == 3
