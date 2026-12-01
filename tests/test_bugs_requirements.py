"""Platform filtering never silently drops ordinary benchmark requirements."""
import importlib.util
from pathlib import Path


SOURCE=Path(__file__).resolve().parents[1]/'scripts/prepare_bugsinpy_cases.py'
spec=importlib.util.spec_from_file_location('bugs_prepare',SOURCE)
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_linux_requirements_records_only_windows_packages():
    filtered,excluded=module.linux_requirements(
        b'pytest==7.4.4\r\npywin32==227\r\npypiwin32>=1\r\npywin32-extra==1\r\n')
    assert excluded==['pywin32==227','pypiwin32>=1']
    assert filtered==b'pytest==7.4.4\npywin32-extra==1\n'


def test_utf16_official_requirements_are_normalized():
    raw='pytest==5.4.3\r\npywin32==227\r\n'.encode('utf-16')
    filtered,excluded=module.linux_requirements(raw)
    assert filtered==b'pytest==5.4.3\n'
    assert excluded==['pywin32==227']
