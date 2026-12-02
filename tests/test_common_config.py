import pytest

from trainingprogram.common import ensure_config


def test_resume_accepts_json_equivalent_seed_sequence(tmp_path):
    ensure_config(tmp_path, {"seeds": (2026, 2027, 2028), "model": "frozen"})
    ensure_config(tmp_path, {"seeds": (2026, 2027, 2028), "model": "frozen"})
    with pytest.raises(ValueError, match="Run configuration changed"):
        ensure_config(tmp_path, {"seeds": (2026, 2027, 2029), "model": "frozen"})
