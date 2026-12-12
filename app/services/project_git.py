"""Read-only Git evidence for an ordinary local checkout. No project commands."""
from __future__ import annotations

import os
from pathlib import Path
import re
import subprocess

from app.services import file_stamp


def stamp(path):
    try:
        os.lstat(path)
    except FileNotFoundError:
        return None
    token = file_stamp.file_token(str(path))
    if not token or not path.is_file():
        raise ValueError("git_unknown")
    return token


UNSUPPORTED = ("index.lock", "commondir", "objects/info/alternates",
               "objects/info/http-alternates", "info/sparse-checkout", "MERGE_HEAD",
               "rebase-merge", "rebase-apply", "shallow", "config.worktree")


def snapshot(root, directories):
    meta = root / ".git"
    if file_stamp.path_issue(str(meta)) or not meta.is_dir():
        raise ValueError("git_unknown")
    for name in ("objects", "refs", "info"):
        folder = meta / name
        if folder.exists() and file_stamp.path_issue(str(folder)):
            raise ValueError("git_unknown")
    absent = {meta / name: stamp(meta / name) for name in UNSUPPORTED}
    if any(absent.values()):
        raise ValueError("git_unknown")
    paths = {meta / name for name in ("index", "HEAD", "packed-refs", "config", "info/exclude")}
    for name in ("index", "HEAD", "config"):
        if not stamp(meta / name):
            raise ValueError("git_unknown")
    if (meta / "config").stat().st_size > 65536 or (meta / "HEAD").stat().st_size > 1024:
        raise ValueError("git_unknown")
    head = (meta / "HEAD").read_text("utf-8").strip()
    if head.startswith("ref: refs/heads/"):
        ref = head[5:]
        if not re.fullmatch(r"refs/heads/[\w./-]+", ref) or ".." in ref:
            raise ValueError("git_unknown")
        paths.add(meta / ref)
    elif not re.fullmatch("[0-9a-f]{40}", head):
        raise ValueError("git_unknown")
    for directory in directories:
        if not directory.is_relative_to(root):
            raise ValueError("git_unknown")
        while True:
            paths.add(directory / ".gitignore")
            if directory == root:
                break
            directory = directory.parent
    return absent | {p: stamp(p) for p in paths}


def _git(root, *args, data=b"", config_only=False):
    # Do not trust the scanned directory, the user's PATH or Git environment.
    import winreg
    with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\GitForWindows") as key:
        install = Path(winreg.QueryValueEx(key, "InstallPath")[0])
    exe = install / "cmd" / "git.exe"
    if (not exe.is_absolute() or exe.is_relative_to(root) or file_stamp.path_issue(str(exe))
            or not exe.is_file()):
        raise ValueError("git_unknown")
    env = dict(SystemRoot=os.environ["SystemRoot"], GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL="NUL", GIT_TERMINAL_PROMPT="0", GIT_OPTIONAL_LOCKS="0",
               GIT_NO_LAZY_FETCH="1", GIT_NO_REPLACE_OBJECTS="1", GIT_ALLOW_PROTOCOL="")
    cmd = [str(exe), "--no-pager"]
    if config_only:
        # Parse Git syntax outside the checkout, without following include directives.
        cmd += ["config", "--file", str(root / ".git/config"), "--no-includes",
                "--name-only", "--list", "-z"]
    else:
        env.update(GIT_DIR=str(root / ".git"), GIT_WORK_TREE=str(root))
        cmd += ["-C", str(root), "-c", "core.fsmonitor=false", "-c", "core.hooksPath=NUL",
                "-c", "core.excludesFile=NUL", "-c", "protocol.allow=never",
                "-c", "core.untrackedCache=false", *args]
    result = subprocess.run(cmd, cwd=install, env=env, input=data, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, timeout=15, creationflags=subprocess.CREATE_NO_WINDOW)
    if result.returncode or result.stderr or len(result.stdout) > 64 << 20:
        raise ValueError("git_unknown")
    return result.stdout.decode("utf-8").removesuffix("\0").split("\0") if result.stdout else []


def evidence(root, paths, stop):
    """Take an observation on each side of the batched queries."""
    dirs = {p.parent for p in paths}
    try:
        if stop():
            raise ValueError("cancelled")
        before = snapshot(root, dirs)
        keys = _git(root, config_only=True)
        for key in keys:
            key = key.casefold()
            if (key.startswith(("include.", "includeif.", "extensions.", "filter.", "submodule."))
                    or key in {"core.worktree", "core.splitindex", "core.sparsecheckout",
                               "core.fsmonitor", "core.hookspath"}
                    or key.endswith((".promisor", ".partialclonefilter"))):
                raise ValueError("git_unknown")
        config = root / ".git/config"
        if stop() or not keys or stamp(config) != before[config]:
            raise ValueError("git_unknown")
        index = _git(root, "ls-files", "--stage", "-z")
        tracked = set()
        for item in index:
            mode, _, stage_path = item.split(" ", 2)
            stage, name = stage_path.split("\t", 1)
            if stage != "0" or mode == "160000":
                raise ValueError("git_unknown")
            tracked.add(name.casefold())
        if stop():
            raise ValueError("cancelled")
        tracked.update(n.casefold() for n in _git(root, "ls-tree", "-rz", "--name-only", "HEAD"))
        if stop():
            raise ValueError("cancelled")
        names = {p.relative_to(root).as_posix(): p for p in paths}
        data = "".join(n + "\0" for n in names).encode()
        ignored = _git(root, "check-ignore", "--no-index", "--stdin", "-v", "-z", data=data)
        if len(ignored) % 4 or stop() or snapshot(root, dirs) != before:
            raise ValueError("git_unknown")
        allowed = set()
        for source, _, pattern, name in zip(*[iter(ignored)] * 4):
            path = names[name]
            rule = root / source
            if (name.casefold() not in tracked and pattern and not pattern.startswith("!")
                    and rule.name == ".gitignore" and rule in before and before[rule]):
                allowed.add(path)
        return before, allowed
    except (OSError, KeyError, UnicodeError, subprocess.SubprocessError) as exc:
        raise ValueError("git_unknown") from exc
