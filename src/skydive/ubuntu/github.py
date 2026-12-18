"""Upload a local folder to an existing GitHub repository with git + the signed-in `gh` CLI.

`plan_upload` only looks; `execute_upload` acts. Never force-pushes and never changes an
existing `origin` that points elsewhere.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from ..secrets import redact

MAX_FILE_BYTES = 100 * 1024 * 1024  # GitHub rejects larger files
DEFAULT_EXCLUDES = (".venv/", "venv/", "node_modules/", "__pycache__/", ".env", ".DS_Store")
_SECRET_NAMES = re.compile(
    r"(?:^|/)(?:\.env(?:\.(?!example|sample|template)\w+)?|id_(?:rsa|dsa|ecdsa|ed25519)|.*\.(?:pem|p12|pfx|key|keystore)|"
    r"credentials(?:\.json)?|api[_-]?keys?(?:\.\w+)?|secrets?\.(?:json|ya?ml|toml|txt))$",
    re.I,
)
_SECRET_TEXT = re.compile(
    r"\bgh[pousr]_[A-Za-z0-9]{30,}|\bgithub_pat_\w{30,}|\bAKIA[0-9A-Z]{16}\b|\bxox[abp]-[\w-]{20,}|"
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\bsk-[A-Za-z0-9_-]{24,}|\bAIza[\w-]{30,}|\bgsk_\w{24,}"
)


class UploadError(RuntimeError):
    pass


@dataclass
class Repo:
    name: str  # owner/name
    url: str
    private: bool = True
    default_branch: str = ""


@dataclass
class UploadPlan:
    folder: Path
    repo: Repo
    files: int
    size: int
    new_git: bool
    suspicious: list[str] = field(default_factory=list)

    def describe(self) -> str:
        text = (
            f"Upload {self.files} files ({self.size / 1e6:.1f} MB) from {self.folder} to "
            f"{self.repo.name}, which is {'private' if self.repo.private else 'PUBLIC: anyone can see them'}."
        )
        if self.suspicious:
            more = f" and {len(self.suspicious) - 5} more" if len(self.suspicious) > 5 else ""
            text += f" WARNING, possible passwords or keys in: {', '.join(self.suspicious[:5])}{more}."
        return text


def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _run(argv: list[str], cwd: Path | None = None, timeout: float = 60, check: bool = True) -> str:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
    try:
        res = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except FileNotFoundError as exc:
        raise UploadError(f"`{argv[0]}` is not installed") from exc
    except subprocess.TimeoutExpired as exc:
        raise UploadError(f"`{' '.join(argv[:2])}` took longer than {timeout:.0f}s") from exc
    if check and res.returncode != 0:
        raise UploadError(redact((res.stderr or res.stdout).strip())[-400:] or f"{argv[0]} failed")
    return res.stdout.strip()


def _loose(name: str) -> str:
    """Like `_norm`, also ignoring plural s: dictation often drops or adds it."""
    return "".join(w[:-1] if len(w) > 3 and w.endswith("s") else w for w in re.findall(r"[a-z0-9]+", name.lower()))


def _ends_with_folders(path: Path, home: Path, want: str, key) -> bool:
    """True if the last one or more folder names of `path`, read together, are `want`."""
    tail = ""
    for part in reversed(path.relative_to(home).parts):
        tail = key(part) + tail
        if len(tail) >= len(want):
            return tail == want
    return False


def find_folder(spoken: str, *, prefix: bool = False) -> Path:
    """Find the folder even if dictated loosely.

    Works for a name ("skydive ubuntu") and for a path said in any way: "personal projects/skydive.ubuntu",
    "desktop personal projects REA", "desktop slash personal project slash REA".
    With `prefix`, the first word(s) of a name are enough if only one folder fits ("skydive" -> Skydive_Ubuntu).
    """
    text = re.sub(r"\s+(?:forward\s+)?slash\s+", "/", spoken.strip(), flags=re.I)
    raw = Path(text).expanduser()
    home = Path.home()
    if raw.is_absolute():
        cur = Path(raw.anchor)
        for part in raw.parts[1:]:
            if (cur / part).is_dir():
                cur = cur / part
                continue
            subs = [d for d in cur.iterdir() if d.is_dir()] if cur.is_dir() else []
            hits: list[Path] = []
            for key in (_norm, _loose):
                hits = hits or [d for d in subs if key(d.name) == key(part) != ""]
            if len(hits) != 1:
                raise UploadError(f"no folder '{part}' in {cur}")
            cur = hits[0]
        return cur.resolve()

    level = [home]
    starts: list[Path] = []
    start = re.findall(r"[a-z0-9]+", text.lower())
    for _ in range(4):
        found: list[Path] = []
        for base in level:
            try:
                found += [d for d in base.iterdir() if d.is_dir() and not d.is_symlink() and d.name[0] != "."]
            except OSError:
                continue
        for key in (_norm, _loose):
            want = key(text)
            hits = [d for d in found if want and _ends_with_folders(d, home, want, key)]
            if len(hits) == 1:
                return hits[0].resolve()
            if hits:
                raise UploadError(f"several folders match '{spoken}': {', '.join(map(str, hits[:5]))}")
        starts += [d for d in found if start and re.findall(r"[a-z0-9]+", d.name.lower())[: len(start)] == start]
        level = [d for d in found if d.name not in {"node_modules", "snap", "venv"}]
    if prefix and len(starts) == 1:
        return starts[0].resolve()
    if prefix and starts:
        raise UploadError(f"several folders match '{spoken}': {', '.join(map(str, starts[:5]))}")
    raise UploadError(f"no folder named '{spoken}'")


def resolve_folder(spoken: str) -> Path:
    """The folder to upload: like `find_folder`, but never the whole home folder."""
    home = Path.home()
    found = find_folder(spoken)
    if found in {Path("/"), home, *(home / n for n in ("Desktop", "Documents", "Downloads"))} or found in home.parents:
        raise UploadError(f"refusing to upload all of {found}; name one project folder")
    return found


def find_repo(spoken: str) -> Repo:
    name = re.sub(r"^(?:https?://)?github\.com/|\.git$", "", spoken.strip()).strip("/")
    listing = "nameWithOwner,url,isPrivate,defaultBranchRef"
    if "/" in name:
        items = [json.loads(_run(["gh", "repo", "view", name, "--json", listing]))]
    else:
        items = json.loads(_run(["gh", "repo", "list", "--limit", "500", "--json", listing]))
        items = [r for r in items if _norm(r["nameWithOwner"].split("/")[1]) == _norm(name)]
    if len(items) != 1:
        raise UploadError(f"no GitHub repository named '{spoken}' in your account; create it first")
    r = items[0]
    return Repo(r["nameWithOwner"], r["url"] + ".git", r["isPrivate"], (r.get("defaultBranchRef") or {}).get("name") or "")


def _own_git(folder: Path) -> bool:
    return (folder / ".git").exists()


def _files_to_upload(folder: Path) -> list[str]:
    args = ["ls-files", "-z", "-c", "-o", "--exclude-standard"]
    if _own_git(folder):
        out = _run(["git", *args], cwd=folder)
    else:
        tmp = tempfile.mkdtemp(prefix="skydive-git-")  # list files without creating .git in the folder
        try:
            _run(["git", "init", "-q", "--bare", tmp])
            _write_excludes(Path(tmp))
            out = _run(["git", f"--git-dir={tmp}", f"--work-tree={folder}", *args], cwd=folder)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    return sorted({f for f in out.split("\0") if f and (folder / f).is_file()})


def _write_excludes(git_dir: Path) -> None:
    (git_dir / "info").mkdir(exist_ok=True)
    (git_dir / "info" / "exclude").write_text("\n".join(DEFAULT_EXCLUDES) + "\n")


def plan_upload(folder: str, repo: str) -> UploadPlan:
    path = resolve_folder(folder)
    target = find_repo(repo)
    files = _files_to_upload(path)
    if not files:
        raise UploadError(f"{path} has no files to upload")
    size, suspicious = 0, []
    for f in files:
        p = path / f
        n = p.stat().st_size
        if n > MAX_FILE_BYTES:
            raise UploadError(f"{f} is {n / 1e6:.0f} MB; GitHub's limit is 100 MB")
        size += n
        if _SECRET_NAMES.search(f) or (n < 1_000_000 and _SECRET_TEXT.search(p.read_text("utf-8", errors="ignore"))):
            suspicious.append(f)
    return UploadPlan(path, target, len(files), size, not _own_git(path), suspicious)


def execute_upload(plan: UploadPlan) -> str:
    folder, repo = plan.folder, plan.repo
    if plan.new_git:
        _run(["git", "init", "-q", "-b", repo.default_branch or "main"], cwd=folder)
        _write_excludes(folder / ".git")
    _run(["git", "add", "-A"], cwd=folder, timeout=300)
    if _run(["git", "status", "--porcelain"], cwd=folder):
        has_commit = bool(_run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=folder, check=False))
        _run(["git", "commit", "-q", "-m", "Update project files" if has_commit else "Initial commit"], cwd=folder, timeout=300)
    branch = repo.default_branch or _run(["git", "branch", "--show-current"], cwd=folder) or "main"
    if not _run(["git", "remote", "get-url", "origin"], cwd=folder, check=False):
        _run(["git", "remote", "add", "origin", repo.url], cwd=folder)
    auth = ["-c", "credential.helper=", "-c", "credential.helper=!gh auth git-credential"]
    try:
        _run(["git", *auth, "push", repo.url, f"HEAD:refs/heads/{branch}"], cwd=folder, timeout=900)
    except UploadError as exc:
        if "rejected" in str(exc) or "fetch first" in str(exc):
            raise UploadError(f"{repo.name} already has different content, so nothing was overwritten") from exc
        raise
    # Trust the server, not the exit code
    head = _run(["git", "rev-parse", "HEAD"], cwd=folder)
    remote = _run(["git", *auth, "ls-remote", repo.url, f"refs/heads/{branch}"], cwd=folder)
    if not remote.startswith(head):
        raise UploadError("push finished but GitHub does not show the new commit")
    return f"uploaded {plan.files} files to {repo.url.removesuffix('.git')} (branch {branch}), verified on GitHub"
