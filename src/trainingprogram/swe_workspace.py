"""Persistent per-issue containers; no host mounts or evaluation data in tasks."""
from __future__ import annotations

import hashlib
import json
import re
import subprocess
import threading
from pathlib import Path

from .common import digest, read_json, write_json, safe_name, exclusive, ensure_config


def capture(argv, timeout=60, limit=65536):
    """Drain output continuously while retaining only a bounded prefix."""
    process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    retained = bytearray()
    total = 0

    def drain():
        nonlocal total
        while chunk := process.stdout.read(8192):
            total += len(chunk)
            retained.extend(chunk[:max(0, limit - len(retained))])

    reader = threading.Thread(target=drain, daemon=True)
    reader.start()
    timed_out = False
    try:
        process.wait(timeout=timeout)
    except subprocess.TimeoutExpired:
        timed_out = True
        process.kill()
        process.wait(timeout=10)
    reader.join(timeout=10)
    if reader.is_alive():
        raise RuntimeError("Output stream did not close")
    return {"returncode": process.returncode, "timeout": timed_out,
            "output": retained.decode("utf-8", errors="replace"),
            "output_bytes": total, "truncated": total > limit}


FILE_TOOL = r'''
import hashlib,json,os,pathlib,sys
root=pathlib.Path('/testbed').resolve()
tool,args=json.loads(sys.argv[1])
def path(name):
    p=root/name
    if (p.is_symlink() or os.path.commonpath([str(root),str(p.resolve())])!=str(root)
            or '.git' in p.relative_to(root).parts):
        raise ValueError('Path leaves repository or accesses git internals')
    return p.resolve()
def read(p):
    if p.stat().st_size>200000: raise ValueError('File too large; use shell to inspect a bounded range')
    return p.read_text()
if tool=='read_file':
    result=read(path(args['path']))
elif tool=='read_file_range':
    start,end=int(args['start_line']),int(args['end_line'])
    if start<1 or end<start or end-start>=120:
        raise ValueError('Read range must contain 1 to 120 lines')
    lines=read(path(args['path'])).splitlines()
    result='\n'.join(f'{i}: {lines[i-1]}' for i in range(start,min(end,len(lines))+1))
    if len(json.dumps(result))>3000:
        raise ValueError('Range output exceeds 3000 characters; request fewer lines')
elif tool=='apply_patch':
    p=path(args['path']); before=read(p)
    if hashlib.sha256(before.encode()).hexdigest()!=args['expected_sha256']:
        raise ValueError('File changed since patch preparation')
    if not args['before'] or before.count(args['before'])!=1 or args['before']==args['after']:
        raise ValueError('Patch must have one unique match and change the file')
    after=before.replace(args['before'],args['after'],1)
    if len(after.encode())>200000: raise ValueError('Patched file too large')
    temp=p.with_name(p.name+'.tp-edit')
    if temp.exists() or temp.is_symlink(): raise ValueError('Temporary path already exists')
    with temp.open('x') as f:
        f.write(after); f.flush(); os.fsync(f.fileno())
    os.chmod(temp,p.stat().st_mode)
    os.replace(temp,p)
    result={'path':args['path'],'sha256':hashlib.sha256(after.encode()).hexdigest()}
else: raise ValueError('Unknown file tool')
print(json.dumps(result))
'''

TEST_DISCOVERY = r'''
import json,pathlib
root=pathlib.Path('/testbed'); tests=root/'tests'
django=tests/'runtests.py'; env=pathlib.Path('/opt/miniconda3/envs/testbed/bin/python')
python=str(env) if env.exists() else 'python'
if django.is_file():
    modules=sorted(p.name for p in tests.iterdir() if p.is_dir() and (p/'tests.py').is_file())
    result={'runner':'Django source checkout','module_names':modules[:120],
        'command_template':python+' tests/runtests.py <module> --noinput --failfast --parallel 1',
        'example':python+' tests/runtests.py '+('file_storage' if 'file_storage' in modules else (modules[0] if modules else '<module>'))+' --noinput --failfast --parallel 1'}
elif (root/'manage.py').is_file():
    result={'runner':'Django application','command_template':python+' manage.py test <app>'}
elif (root/'pytest.ini').is_file() or (root/'pyproject.toml').is_file():
    result={'runner':'Python project','command_template':python+' -m pytest <test_path>'}
else: result={'runner':'unknown','note':'Inspect repository test documentation.'}
print(json.dumps(result))
'''

VERIFY_TREE = r'''
import hashlib,json,subprocess,sys
def entries(commit):
    raw=subprocess.check_output(['git','-C','/testbed','ls-tree','-rz',commit])
    result=[]
    for entry in raw.split(b'\0'):
        if not entry: continue
        meta,path=entry.split(b'\t',1)
        mode,kind,blob=meta.split()
        # Official images may add a setup commit changing regular executable bits.
        if mode in (b'100644',b'100755'): mode=b'100644'
        result.append((mode,kind,blob,path))
    return result
base,head=sys.argv[1:]
a,b=entries(base),entries(head)
changed=subprocess.check_output(['git','-C','/testbed','diff','--name-only','-z',base,head]).split(b'\0')
changed=[p.decode('utf-8','surrogateescape') for p in changed if p]
allowed={'pyproject.toml','setup.cfg','tox.ini'}
if not set(changed)<=allowed: raise ValueError('Image source or tests differ from dataset base commit: '+repr(changed))
original=[item for item in a if item[3].decode('utf-8','surrogateescape') not in allowed]
image=[item for item in b if item[3].decode('utf-8','surrogateescape') not in allowed]
if original!=image: raise ValueError('Image source content differs from dataset base commit')
diff=subprocess.check_output(['git','-C','/testbed','diff','--binary',base,head])
if len(diff)>100000: raise ValueError('Image environment setup diff exceeds limit')
print(json.dumps({'source_content_hash':hashlib.sha256(repr(original).encode()).hexdigest(),
                  'setup_changed_paths':changed,'setup_diff_sha256':hashlib.sha256(diff).hexdigest()}))
'''

SNAPSHOT = r'''
import hashlib,os,pathlib,subprocess
root=pathlib.Path('/testbed')
def git(*args): return subprocess.check_output(['git','-C',str(root),*args])
h=hashlib.sha256(git('rev-parse','HEAD'))
h.update(git('diff','--binary','HEAD'))
for raw in sorted(git('ls-files','--others','--exclude-standard','-z').split(b'\0')):
    if not raw: continue
    h.update(b'\0path\0'+raw+b'\0')
    p=root/os.fsdecode(raw)
    if p.is_symlink():
        h.update(b'link\0'+os.fsencode(os.readlink(p)))
    else:
        if os.path.commonpath([str(root),str(p.resolve())])!=str(root):
            raise ValueError('File escapes workspace')
        with p.open('rb') as f:
            while chunk:=f.read(1048576): h.update(chunk)
print(h.hexdigest())
'''


class DockerWorkspace:
    def __init__(self, directory, issue, memory_gib=8, cpus=2):
        self.directory = Path(directory).resolve()
        self.issue = issue
        self.identity = digest({"directory": str(self.directory), "issue": issue})
        self.name = "tp-swe-" + self.identity[:20]
        self.python = "python3"
        self.config = {"issue": issue, "memory_gib": memory_gib, "cpus": cpus,
                       "network": "none", "pids": 512, "schema": 1}
        if not (re.fullmatch(r'[^\s@]+@sha256:[0-9a-f]{64}', issue["image"]) or
                re.fullmatch(r'sha256:[0-9a-f]{64}', issue["image"])):
            raise ValueError("Pinned image required")
        if not 1 <= memory_gib <= 12 or not 0 < cpus <= 4:
            raise ValueError("Invalid local worker resource limits")

    def _docker(self, *args, timeout=60, limit=65536):
        return capture(["docker", *args], timeout, limit)

    def _checked(self, *args, timeout=60):
        result = self._docker(*args, timeout=timeout)
        if result["returncode"] or result["timeout"]:
            raise RuntimeError(result["output"])
        return result["output"].strip()

    def _inspect(self):
        result = self._docker("container", "inspect", self.name)
        if result["returncode"]:
            # A daemon failure is not evidence of a missing container.
            if "No such" in result["output"]:
                return None
            raise RuntimeError(result["output"])
        item = json.loads(result["output"])[0]
        if item["Config"].get("Labels", {}).get("trainingprogram.owner") != self.identity:
            raise RuntimeError("Container ownership mismatch")
        if item["Config"]["Image"] != self.issue["image"] or item.get("Mounts"):
            raise RuntimeError("Unexpected image or host mounts")
        host = item["HostConfig"]
        if host["NetworkMode"] != "none" or host.get("Privileged"):
            raise RuntimeError("Container isolation changed")
        return item

    def start(self):
        with exclusive(self.directory / ".workspace.lock"):
            ensure_config(self.directory, self.config)
            item = self._inspect()
            if item is None:
                # Do not recreate a disappeared workspace and pretend checkpoint recovery.
                if (self.directory / "created.json").exists():
                    raise RuntimeError("Task container missing; cannot restore workspace from conversation alone")
                self._checked("create", "--name", self.name, "--label", "trainingprogram.owner=" + self.identity,
                    "--network", "none", "--memory", f"{self.config['memory_gib']}g", "--memory-swap", f"{self.config['memory_gib']}g",
                    "--cpus", str(self.config["cpus"]), "--pids-limit", "512", "--cap-drop", "ALL",
                    "--security-opt", "no-new-privileges", "--workdir", "/testbed", "--entrypoint", "/bin/bash",
                    self.issue["image"], "-lc", "sleep infinity")
                write_json(self.directory / "created.json", {"container": self.name})
            self._checked("start", self.name)
            self.python = self._checked("exec", self.name, "sh", "-c",
                "if test -x /opt/miniconda3/bin/python; then printf /opt/miniconda3/bin/python; else printf python3; fi")
            head = self._checked("exec", self.name, "git", "-C", "/testbed", "rev-parse", "HEAD")
            baseline_path = self.directory / "baseline.json"
            if baseline_path.exists():
                matches = head == read_json(baseline_path)["image_head"]
            else:
                try:
                    baseline = json.loads(self._checked("exec", self.name, self.python, "-c",
                                                 VERIFY_TREE, self.issue["base_commit"], head)
                    )
                    write_json(baseline_path, {"image_head": head, "dataset_base": self.issue["base_commit"],
                                              **baseline})
                    matches = True
                except RuntimeError:
                    matches = False
            if not matches:
                self._checked("stop", "--time", "1", self.name)
                raise RuntimeError("Repository source or checkpoint HEAD differs from verified baseline")
            current = self.fingerprint()
            checkpoint = self.directory / "workspace-state.json"
            if checkpoint.exists() and read_json(checkpoint)["fingerprint"] != current:
                self._checked("stop", "--time", "1", self.name)
                raise RuntimeError("Workspace files changed outside the recorded tool sequence")
            write_json(checkpoint, {"fingerprint": current})
        return self.name

    def fingerprint(self):
        self._inspect()
        return self._checked("exec", self.name, self.python, "-c", SNAPSHOT)

    def stop(self):
        if self._inspect() is not None:
            self._checked("stop", "--time", "1", self.name)

    def call(self, tool, args, operation_id, timeout=60):
        safe_name(operation_id)
        if tool not in {"read_file", "read_file_range", "apply_patch", "discover_tests", "shell"}:
            raise ValueError("Unknown workspace tool")
        if not 0 < timeout <= 300:
            raise ValueError("Tool timeout out of range")
        key = digest({"tool": tool, "args": args, "timeout": timeout})
        journal = self.directory / "operations" / (operation_id + ".json")
        with exclusive(self.directory / ".workspace.lock"):
            if journal.exists():
                previous = read_json(journal)
                if previous["key"] != key:
                    raise ValueError("Operation ID reused with different arguments")
                if previous["status"] != "finished":
                    raise RuntimeError("Interrupted operation has uncertain effects; do not silently replay")
                return previous["result"]
            item = self._inspect()
            if item is None or not item["State"]["Running"]:
                raise RuntimeError("Workspace not running; explicit start required")
            if tool == "discover_tests":
                if args: raise ValueError('discover_tests takes no arguments')
                argv = [self.python, "-c", TEST_DISCOVERY]
            elif tool == "shell":
                if set(args) != {"command"} or not isinstance(args["command"], str) or len(args["command"]) > 16000:
                    raise ValueError("Invalid shell request")
                argv = ["env", "LANG=C.UTF-8", "LC_ALL=C.UTF-8", "bash", "-lc", args["command"]]
            else:
                argv = [self.python, "-c", FILE_TOOL, json.dumps([tool, args])]
            write_json(journal, {"key": key, "status": "started", "tool": tool, "args": args})
            result = self._docker("exec", "--workdir", "/testbed", self.name, *argv, timeout=timeout)
            if result["timeout"]:
                # Killing docker exec's client alone does not kill its process in the container.
                self._checked("stop", "--time", "1", self.name)
                result["workspace_stopped"] = True
                # Restart only to record the resulting filesystem, never to replay
                # the timed-out command. Leave the container stopped afterwards.
                self._checked("start", self.name)
                state = self.fingerprint()
                self._checked("stop", "--time", "1", self.name)
            else:
                state = self.fingerprint()
            write_json(self.directory / "workspace-state.json", {"fingerprint": state, "operation": operation_id})
            write_json(journal, {"key": key, "status": "finished", "tool": tool, "args": args, "result": result})
            return result

    def patch(self):
        self._inspect()
        # -N includes new files without staging their content; required for SWE fixes.
        self._checked("exec", self.name, "git", "-C", "/testbed", "add", "-N", ".")
        baseline = read_json(self.directory / "baseline.json")["image_head"]
        result = self._docker("exec", self.name, "git", "-C", "/testbed", "diff", "--binary", baseline, limit=2_000_000)
        if result["returncode"] or result["timeout"] or result["truncated"]:
            raise RuntimeError("Patch export failed or exceeds 2MB")
        write_json(self.directory / "workspace-state.json", {"fingerprint": self.fingerprint(), "operation": "export"})
        return result["output"]
