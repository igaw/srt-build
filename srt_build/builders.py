"""Build hosts: round start's kernels built on other machines.

~/.config/srt-build/builders.yml (or system_config "builders-config"),
not in the repo as it names machines of the lab:

  builders:
    - host: root@builder.lan   # for ssh, by key
      parallel: 2              # kernels at a time (default 1)
      jobs: 10                 # make -j of each (default: its CPUs)
      dir: /srv/srt-build      # the default
    - host: local              # this machine too, dir ~/.cache/srt-build

A build host needs ssh, git and podman, no credential of the lab. For a
round it gets the kernel tree's HEAD and tags (git push into a
repository of its own, only what it doesn't have yet) and this srt-build
(tar), and builds each kernel in a container
(contrib/builder/Containerfile) with srt-build's own config and build
commands. The image and dtb come back here and are installed from here,
as for a kernel built here. "local" does the same without ssh, at the
lowest priority: the same container, so the same compilers.

A host that doesn't answer is left out; with none left, or changes in
the kernel tree that aren't committed, the kernels are built here.
"""

import contextlib
import hashlib
import io
import os
import platform
import queue
import re
import shlex
import signal
import subprocess
import tarfile
import tempfile
import threading

import yaml

BUILDERS_CONFIG = os.path.expanduser("~/.config/srt-build/builders.yml")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONTAINERFILE = "contrib/builder/Containerfile"
# What of the checkout a build host needs.
TOOL = ("srt-build", "srt_build", "configs", "config.yml", CONTAINERFILE)
SSH = ("ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5",
       "-o", "ServerAliveInterval=15")  # fmt: skip
LOCAL = "local"
COMPILERS = ("gcc", "aarch64-linux-gnu-gcc", "arm-linux-gnu-gcc")


class BuilderError(Exception):
    """A build host can't be used, or a build on it failed."""


def _last_lines(text, n=1):
    lines = [line for line in (text or "").splitlines() if line.strip()]
    return "\n".join(lines[-n:]) or "no output"


def _git(*args):
    r = subprocess.run(["git", *args], capture_output=True, text=True)
    if r.returncode:
        raise BuilderError(f"git {args[0]}: {_last_lines(r.stderr)}")
    return r.stdout


def _positive(entry, key):
    value = entry.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SystemExit(f"builders: {key} of {entry['host']}: a number from 1 on")
    return value


def load_builders(system_config):
    """The build hosts configured, [] without the file."""
    path = os.path.expanduser(system_config.get("builders-config", BUILDERS_CONFIG))
    try:
        with open(path) as f:
            entries = (yaml.safe_load(f) or {}).get("builders") or []
    except FileNotFoundError:
        return []
    except (OSError, yaml.YAMLError, AttributeError) as exc:
        raise SystemExit(f"{path}: {exc}") from None
    out = []
    for e in entries:
        host = e.get("host") if isinstance(e, dict) else None
        if not isinstance(host, str) or not host or host.startswith("-"):
            raise SystemExit(f"{path}: each builder needs a host")
        out.append(
            Builder(
                host,
                e.get("dir"),
                _positive(e, "parallel") or 1,
                _positive(e, "jobs"),
            )
        )
    return out


def tree_name():
    """The kernel tree's name on a build host, its directory's here."""
    top = _git("rev-parse", "--show-toplevel").strip()
    return re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename(top)).lstrip(".-")


def tree_changes():
    """Whether tracked files of the kernel tree have local changes: a
    build host gets commits only."""
    return bool(_git("status", "--porcelain", "--untracked-files=no").strip())


def _no_cache(info):
    return None if "__pycache__" in info.name else info


def tool_tar():
    """This srt-build as a tar, local changes included."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name in TOOL:
            tar.add(os.path.join(ROOT, name), arcname=name, filter=_no_cache)
    return buf.getvalue()


def image_name():
    """The container image, named after its Containerfile."""
    with open(os.path.join(ROOT, CONTAINERFILE), "rb") as f:
        return "localhost/srt-build:" + hashlib.sha256(f.read()).hexdigest()[:12]


class Builder:
    def __init__(self, host, path=None, parallel=1, jobs=None):
        self.host = host
        self.local = host == LOCAL
        if self.local:
            self.name = platform.node().partition(".")[0] or LOCAL
            path = os.path.abspath(os.path.expanduser(path or "~/.cache/srt-build"))
        else:
            self.name = host.rpartition("@")[2]
        self.dir = (path or "/srv/srt-build").rstrip("/")
        self.parallel = parallel
        self.jobs = jobs
        self.tree = None
        self.toolchain = None

    def run(self, script, data=None):
        """Run a bash script on the host; its stdout as bytes."""
        if self.local:
            command = ["nice", "-n", "19", "bash", "-ec", script]
        else:
            command = [*SSH, self.host, "bash -ec " + shlex.quote(script)]
        r = subprocess.run(
            command,
            input=data,
            stdin=subprocess.DEVNULL if data is None else None,
            capture_output=True,
        )
        if r.returncode:
            text = (r.stdout[-20000:] + b"\n" + r.stderr).decode(errors="replace")
            raise BuilderError(_last_lines(text, 1 if r.returncode == 255 else 20))
        return r.stdout

    def paths(self):
        """(repository, kernel tree, srt-build) on the host."""
        q, d, t = shlex.quote, self.dir, self.tree
        return q(f"{d}/linux.git"), q(f"{d}/trees/{t}"), q(f"{d}/tool/{t}")

    def prepare(self, tree, tool):
        """Get the host ready to build HEAD: repository, tree, srt-build
        and container image, nothing left of an interrupted run."""
        self.tree = tree
        repo, src, tooldir = self.paths()
        self.stop()
        self.run(
            f"rm -rf {shlex.quote(self.dir)}/out/{shlex.quote(tree)}--*\n"
            f"mkdir -p {shlex.quote(self.dir)}/{{out,trees,tool}}\n"
            f"[ -d {repo} ] || git init -q --bare {repo}"
        )
        self.push()
        ref = shlex.quote(f"refs/srt-build/{tree}")
        self.run(
            f"git -C {repo} worktree prune\n"
            f"if ! {{ git -C {src} checkout -q --force --detach {ref} &&\n"
            f"        git -C {src} clean -fdxq; }} 2>/dev/null; then\n"
            f"  rm -rf {src}; git -C {repo} worktree prune\n"
            f"  git -C {repo} worktree add -q --force --detach {src} {ref}\n"
            f"fi"
        )
        self.run(f"rm -rf {tooldir}; mkdir {tooldir}; tar -C {tooldir} -xf -", tool)
        image = image_name()
        self.run(
            f"podman image exists {image} ||\n"
            f"  podman build --network host -t {image} - <{tooldir}/{CONTAINERFILE}"
        )
        versions = "; ".join(f"{c} --version | head -n 1" for c in COMPILERS)
        # As build() runs it: a host whose container can't use the
        # directories is left out here, before a build fails on it.
        out_dir = shlex.quote(f"{self.dir}/out")
        check = (
            f"test -r Makefile && test -w {out_dir} ||"
            f" {{ echo the container has no access to {out_dir} >&2; exit 1; }}\n"
            f"{versions}"
        )
        check = shlex.quote(check)
        out = self.run(f"podman run --rm {self.mount()} {image} sh -c {check}")
        self.toolchain = ", ".join(out.decode().split("\n")).strip(", ")

    def mount(self):
        """podman's options for the directories and the kernel tree."""
        d = shlex.quote(self.dir)
        # SELinux (Fedora) keeps a container out of the home directory.
        selinux = "--security-opt label=disable " if self.local else ""
        return f"{selinux}-v {d}:{d} -w {self.paths()[1]}"

    def push(self):
        """HEAD and the tags the kernel's version comes from. The tags on
        HEAD by force: a release made again has the same tag."""
        tags = _git("tag", "--points-at", "HEAD").split()
        env = {**os.environ, "GIT_SSH_COMMAND": shlex.join(SSH)}
        repo = f"{self.dir}/linux.git"
        r = subprocess.run(
            ["git", "push", "--quiet", "--no-verify", "--follow-tags",
             repo if self.local else f"{self.host}:{repo}",
             f"+HEAD:refs/srt-build/{self.tree}",
             *(f"+refs/tags/{t}:refs/tags/{t}" for t in tags)],
            capture_output=True, text=True, stdin=subprocess.DEVNULL, env=env,
        )  # fmt: skip
        if r.returncode:
            raise BuilderError(f"git push: {_last_lines(r.stderr)}")

    def build(self, board, flavor, files, dest):
        """Build a kernel and copy files (of its build directory) to dest."""
        name = f"{self.tree}--{board}--{flavor}"
        tooldir = self.paths()[2]
        out = shlex.quote(f"{self.dir}/out/{name}")
        tool = f"{tooldir}/srt-build --builddir {out}"
        jobs = f" -j {self.jobs}" if self.jobs else ""
        board, flavor = shlex.quote(board), shlex.quote(flavor)
        steps = f"{tool} config {board} --flavor {flavor} && {tool} build {board}{jobs}"
        self.run(
            f"rm -rf {out}; mkdir {out}\n"
            f"podman run --rm --network none --hostname srt-build"
            f" --name {shlex.quote('srt-build--' + name)}"
            f" --label {shlex.quote('srt-build.tree=' + self.tree)}"
            f" {self.mount()} {image_name()} sh -c {shlex.quote(steps)}"
        )
        names = " ".join(shlex.quote(f) for f in files)
        # -h: arch/x86_64/boot/bzImage is a link into arch/x86.
        data = self.run(f"tar -C {out} -chf - {names}")
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            tar.extractall(dest, filter="data")
        self.run(f"rm -rf {out}")

    def stop(self):
        """End this tree's builds on the host (none: nothing happens)."""
        label = shlex.quote(f"label=srt-build.tree={self.tree}")
        self.run(f"podman ps -aq --filter {label} | xargs -r podman rm -f -t 0")


def _prepare_all(hosts, tree, tool):
    """Prepare the hosts at the same time; {builder: error}."""
    errors = {}

    def prepare(b):
        try:
            b.prepare(tree, tool)
        except (BuilderError, OSError) as exc:
            errors[b] = exc

    threads = [threading.Thread(target=prepare, args=(b,), daemon=True) for b in hosts]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return errors


def _same_compilers(hosts, say):
    """The hosts with the first one's compilers: one round, one
    compiler, else its boards don't compare."""
    out = []
    for b in hosts:
        if b.toolchain == hosts[0].toolchain:
            out.append(b)
        else:
            say(
                f"warning: {b.name} left out: its compilers ({b.toolchain}) "
                f"aren't {hosts[0].name}'s ({hosts[0].toolchain})"
            )
    return out


def usable_builders(hosts, say=print):
    """The hosts ready to build the kernel tree here; [] to build here."""
    if not hosts:
        return []
    try:
        if tree_changes():
            say("the kernel tree has changes that aren't committed: building here")
            return []
        tree, tool = tree_name(), tool_tar()
    except (BuilderError, OSError) as exc:
        say(f"building here: {exc}")
        return []
    names = ", ".join(b.name for b in hosts)
    say(f"preparing {names} (the first time takes some minutes)")
    with _interruptible():
        errors = _prepare_all(hosts, tree, tool)
    for b, exc in errors.items():
        say(f"warning: {b.name} left out: {exc}")
    ready = _same_compilers([b for b in hosts if b not in errors], say)
    if not ready:
        say("no build host: building here")
    return ready


@contextlib.contextmanager
def _interruptible():
    """Ctrl-C and SIGTERM raise here: core.setup's handlers only work
    while the event loop runs, not while waiting for a build host."""

    def stop(signum, frame):
        raise KeyboardInterrupt

    if threading.current_thread() is not threading.main_thread():
        yield
        return
    old = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)


def _worker(builder, todo, events, stopped):
    while not stopped.is_set():
        try:
            board, flavor, files = todo.get_nowait()
        except queue.Empty:
            return
        events.put(("start", builder, board, flavor, None))
        tmp = tempfile.TemporaryDirectory(prefix=f"srt-build-{board}-{flavor}-")
        try:
            builder.build(board, flavor, files, tmp.name)
        except Exception as exc:  # anything: the round stops, never waits
            tmp.cleanup()
            events.put(("failed", builder, board, flavor, exc))
            return
        events.put(("built", builder, board, flavor, tmp))


def _end(builders, workers, events):
    """End the builds still running; no container or directory stays."""
    for b in builders:
        with contextlib.suppress(BuilderError, OSError):
            b.stop()
    for w in workers:  # they remove their directories
        if w.ident:
            w.join(5)
    while not events.empty():  # built, not installed
        value = events.get()[-1]
        if isinstance(value, tempfile.TemporaryDirectory):
            value.cleanup()


def build_all(builders, plan, install, progress):
    """Build plan ([(board, flavor, files)]) on the hosts. install(board,
    flavor, directory) runs here, one after another, as each kernel
    comes in. The first failure ends the other builds and stops."""
    todo, events, stopped = queue.Queue(), queue.Queue(), threading.Event()
    for item in plan:
        todo.put(item)
    left = len(plan)
    workers = [
        threading.Thread(target=_worker, args=(b, todo, events, stopped), daemon=True)
        for b in builders
        for _ in range(b.parallel)
    ]
    with _interruptible():
        try:
            for w in workers:
                w.start()
            while left:
                what, b, board, flavor, value = events.get()
                if what == "start":
                    progress.start(board, flavor, b.name)
                elif what == "failed":
                    raise SystemExit(
                        f"{board} {flavor}: build failed on {b.name}, "
                        f"nothing submitted\n{value}"
                    )
                else:
                    with value as directory:
                        progress.installing(board, flavor)
                        install(board, flavor, directory)
                    progress.finish(board, flavor)
                    left -= 1
        except BaseException:
            stopped.set()
            _end(builders, workers, events)
            raise
