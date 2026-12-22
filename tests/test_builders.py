"""Build hosts (builders.py): ssh and podman are scripts here, so the
host is a directory of this machine; git and tar are the real ones."""

import os
import subprocess
import threading

import pytest

from srt_build import builders, progress

SSH = r"""#!/bin/bash
# ssh [-o opt]... host command: runs it here
while [ "$1" = -o ]; do shift 2; done
host=$1; shift
echo "$host $*" >> "$FAKE/ssh.log"
if [ "$host" = root@down ]; then echo "ssh: no route to host" >&2; exit 255; fi
export FAKE_HOST=$host
exec bash -c "$*"
"""
PODMAN = r"""#!/bin/bash
# image exists, build, ps, rm, run: a build writes its board and flavor
echo "$*" >> "$FAKE/podman.log"
case "$1" in
image) [ -e "$FAKE/image-$FAKE_HOST" ] ;;
build) cat > "$FAKE/image-$FAKE_HOST" ;;
ps) cat "$FAKE/running" 2>/dev/null || true ;;
rm) rm -f "$FAKE/running" ;;
run)
  if [[ "$*" == *--version* ]]; then
    cat "$FAKE/gcc-$FAKE_HOST" 2>/dev/null || printf 'gcc 16\narm 16\n'; exit; fi
  steps=${@: -1}
  [[ "$steps" =~ --builddir\ ([^ ]+)\ config\ ([^ ]+)\ --flavor\ ([^ ]+) ]]
  out=${BASH_REMATCH[1]} what="${BASH_REMATCH[2]} ${BASH_REMATCH[3]}"
  if [ -e "$FAKE/hang" ] && [ "$what" = "c2d rt" ]; then
    echo cid > "$FAKE/running"
    while [ -e "$FAKE/running" ]; do sleep 0.05; done; exit 137; fi
  if [ "$what" = "$(cat "$FAKE/fail" 2>/dev/null)" ]; then
    echo "x.c:1: error: broken" >&2; exit 1; fi
  mkdir -p "$out/arch/boot"; echo "$what" > "$out/arch/real"
  ln -s ../real "$out/arch/boot/Image" ;;  # as x86's bzImage
esac
"""


def git(tree, *args):
    r = subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=tree, capture_output=True, text=True, check=True,
    )  # fmt: skip
    return r.stdout.strip()


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """The fake commands' directory, the kernel tree the cwd."""
    d = tmp_path / "fake"
    d.mkdir()
    for name, text in (("ssh", SSH), ("podman", PODMAN)):
        (d / name).write_text(text)
        (d / name).chmod(0o755)
    monkeypatch.setenv("FAKE", str(d))
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    tree = tmp_path / "v6.12-rt"
    tree.mkdir()
    git(tree, "init", "-q")
    (tree / "Makefile").write_text("one\n")
    git(tree, "add", ".")
    git(tree, "commit", "-qm", "one")
    git(tree, "-c", "tag.gpgSign=false", "tag", "-am", "one", "v1-rt1")
    monkeypatch.chdir(tree)
    return d


@pytest.fixture
def host(tmp_path):
    return builders.Builder("root@one", str(tmp_path / "srv"), 2, 10)


class Progress:
    def __init__(self):
        self.lines = []

    def start(self, *a):
        self.lines.append(("start", *a))

    def installing(self, *a):
        self.lines.append(("installing", *a))

    def finish(self, *a):
        self.lines.append(("finish", *a))


def config(tmp_path, text):
    path = tmp_path / "builders.yml"
    path.write_text(text)
    return {"builders-config": str(path)}


def test_load(tmp_path):
    cfg = config(tmp_path, "builders:\n- {host: root@one, parallel: 2, jobs: 10}\n"
                           "- {host: two}\n")  # fmt: skip
    one, two = builders.load_builders(cfg)
    assert (one.host, one.name, one.parallel, one.jobs) == ("root@one", "one", 2, 10)
    assert (two.dir, two.parallel, two.jobs) == ("/srv/srt-build", 1, None)
    assert builders.load_builders({"builders-config": str(tmp_path / "no")}) == []


@pytest.mark.parametrize(
    "entry",
    ["{jobs: 2}", "{host: -oX}", "one", "{host: a, jobs: 0}", "{host: a, parallel: x}"],
)
def test_load_bad(tmp_path, entry):
    with pytest.raises(SystemExit):
        builders.load_builders(config(tmp_path, f"builders:\n- {entry}\n"))


def test_prepare(fake, host, tmp_path):
    """The host gets HEAD, its tags, srt-build and the image; the next
    time the new HEAD, a tag that moved, nothing old, no new image."""
    assert builders.usable_builders([host]) == [host]
    src = tmp_path / "srv/trees/v6.12-rt"
    assert (src / "Makefile").read_text() == "one\n"
    assert git(src, "describe") == "v1-rt1"
    assert (tmp_path / "srv/tool/v6.12-rt/srt_build/builders.py").exists()
    assert host.toolchain == "gcc 16, arm 16"

    (src / "stale").write_text("")
    (src.parents[1] / "out/v6.12-rt--c2d--rt").mkdir()
    (src.parents[1] / "out/v6.18-rt--c2d--rt").mkdir()
    with open("Makefile", "w") as f:
        f.write("two\n")
    git(".", "commit", "-qam", "two")
    git(".", "-c", "tag.gpgSign=false", "tag", "-fam", "two", "v1-rt1")
    assert builders.usable_builders([host]) == [host]
    assert (src / "Makefile").read_text() == "two\n"
    assert git(src, "describe") == "v1-rt1" and not (src / "stale").exists()
    assert os.listdir(src.parents[1] / "out") == ["v6.18-rt--c2d--rt"]
    log = (fake / "podman.log").read_text()
    assert log.count("build --network host -t localhost/srt-build:") == 1

    # A checkout an interruption broke is made anew.
    (src / ".git").unlink()
    assert builders.usable_builders([host]) == [host]
    assert (src / "Makefile").read_text() == "two\n"


def test_local_changes_build_here(fake, host):
    with open("Makefile", "w") as f:
        f.write("changed\n")
    said = []
    assert builders.usable_builders([host], said.append) == []
    assert "aren't committed" in said[0]
    assert not (fake / "ssh.log").exists()


def test_hosts_left_out(fake, host, tmp_path):
    """A host that is off, or has other compilers than the first."""
    down = builders.Builder("root@down", str(tmp_path / "down"))
    other = builders.Builder("root@other", str(tmp_path / "other"))
    (fake / "gcc-root@other").write_text("gcc 17\narm 16\n")
    said = []
    assert builders.usable_builders([down, host, other], said.append) == [host]
    assert "down left out: ssh: no route to host" in said[1]
    assert "other left out: its compilers (gcc 17, arm 16)" in said[2]
    said.clear()
    assert builders.usable_builders([down], said.append) == []
    assert said[-1] == "no build host: building here"


def test_local(fake, tmp_path, monkeypatch):
    """This machine as a build host: no ssh, the lowest priority, the
    home directory open to the container, beside another host."""
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setattr(builders.platform, "node", lambda: "desk.example")
    monkeypatch.setenv("FAKE_HOST", "local")
    cfg = config(tmp_path, "builders:\n- {host: local, jobs: 8}\n")
    (here,) = builders.load_builders(cfg)
    assert (here.name, here.dir) == ("desk", str(tmp_path / "home/.cache/srt-build"))
    assert builders.usable_builders([here]) == [here]
    assert here.run("nice") == b"19\n"
    got = []

    def install(board, flavor, directory):
        with open(directory + "/arch/boot/Image") as f:
            got.append(f.read().strip())

    plan = [("c2d", "rt", ["arch/boot/Image"])]
    builders.build_all([here], plan, install, Progress())
    assert got == ["c2d rt"] and not (fake / "ssh.log").exists()
    runs = [r for r in (fake / "podman.log").read_text().splitlines() if r[:3] == "run"]
    assert len(runs) == 2 and all("label=disable -v" in r for r in runs)


def test_build_all(fake, host, tmp_path):
    two = builders.Builder("root@two", str(tmp_path / "two"))
    hosts = builders.usable_builders([host, two])
    assert hosts == [host, two]
    plan = [(b, f, ["arch/boot/Image"]) for b in ("c2d", "bbb") for f in ("rt", "vp")]
    got, dirs = {}, []

    def install(board, flavor, directory):
        assert threading.current_thread() is threading.main_thread()
        with open(directory + "/arch/boot/Image") as f:
            got[board, flavor] = f.read().strip()
        dirs.append(directory)

    p = Progress()
    builders.build_all(hosts, plan, install, p)
    assert got == {(b, f): f"{b} {f}" for b, f, _ in plan}
    assert sorted(x[1:] for x in p.lines if x[0] == "finish") == sorted(got)
    assert not any(os.path.exists(d) for d in dirs)
    assert os.listdir(tmp_path / "srv/out") == []
    runs = [r for r in (fake / "podman.log").read_text().splitlines() if "config" in r]
    assert len(runs) == 4 and all("--network none" in r for r in runs)
    assert not any("label=disable" in r for r in runs)


@pytest.mark.parametrize("fails", ["build", "install"])
def test_failure_ends_the_others(fake, host, fails, tmp_path, monkeypatch):
    """The build still running is ended on its host, nothing waits, no
    directory stays."""
    (tmp_path / "tmp").mkdir()
    monkeypatch.setattr(builders.tempfile, "tempdir", str(tmp_path / "tmp"))
    (fake / "hang").write_text("")
    if fails == "build":
        (fake / "fail").write_text("bbb rt")
    hosts = builders.usable_builders([host])
    plan = [(b, "rt", ["arch/boot/Image"]) for b in ("c2d", "bbb", "rpi3-64")]

    def install(board, flavor, directory):
        while not (fake / "running").exists():
            pass
        raise SystemExit("install failed")

    with pytest.raises(SystemExit) as exc:
        builders.build_all(hosts, plan, install, Progress())
    if fails == "build":
        assert "bbb rt: build failed on one, nothing submitted" in str(exc.value)
        assert "x.c:1: error: broken" in str(exc.value)
    assert not (fake / "running").exists()
    assert os.listdir(tmp_path / "tmp") == []


def test_progress_slots(tmp_path):
    """Several at a time: less is left; the times apart from here's."""
    path = str(tmp_path / "times.json")
    progress.save_build_time(path, "c2d", "rt", 400)
    progress.save_build_time(path, "c2d", "rt (build host)", 100)
    progress.save_build_time(path, "c2d", "vp (build host)", 100)
    plan = [("c2d", "rt"), ("c2d", "vp")]
    p = progress.BuildProgress(plan, path, slots=2, where=" (build host)")
    assert p.left(plan) == 100
    assert progress.BuildProgress(plan[:1], path).left(plan[:1]) == 400
