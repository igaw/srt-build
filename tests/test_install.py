"""srt-build install: the image name of a flavor, a failed copy."""

import argparse
from types import SimpleNamespace

from srt_build import helpers
from srt_build.commands import cmd_install


def _ctx(monkeypatch, *argv, ret=0, describe="v6.12.122-rt27\n"):
    ran = []

    def run_cmd(cmd, cwd=None):
        ran.append(" ".join(cmd))
        if cmd[:2] == ["git", "describe"]:
            return (0, describe) if describe else (128, "")
        return (ret, "")

    monkeypatch.setattr(cmd_install, "run_cmd", run_cmd)
    monkeypatch.setattr(helpers, "run_cmd", run_cmd)
    parser = argparse.ArgumentParser()
    cmd_install.add_parser(parser.add_subparsers())
    args = parser.parse_args(["install", "bbb", *argv])
    install = {"lava": "scp zImage root@lava:/a/bbb-image{} && scp b.dtb root@lava:/a/"}
    return SimpleNamespace(args=args, install=install, build_path="/b"), ran


def test_flavor_names_the_image_as_lava_does(monkeypatch):
    ctx, ran = _ctx(monkeypatch, "--dest", "lava", "--flavor", "rt")
    assert cmd_install.cmd_install(ctx) == 0
    assert ran[-1] == (
        "scp zImage root@lava:/a/bbb-image-rt-v6.12.122-rt27 && scp b.dtb root@lava:/a/"
    )


def test_postfix_from_lava(monkeypatch):
    """lava and round start set the postfix themselves."""
    ctx, ran = _ctx(monkeypatch, "--dest", "lava")
    ctx.args.postfix = "-nohz-v6.12.122-rt27"
    cmd_install.cmd_install(ctx)
    assert "bbb-image-nohz-v6.12.122-rt27 " in ran[-1]


def test_failed_copy(monkeypatch):
    ctx, _ = _ctx(monkeypatch, "--dest", "lava", "--flavor", "rt", ret=255)
    assert cmd_install.cmd_install(ctx) == 255


def _lava_postfix(flavor):
    """The postfix lava and round start install a flavor with and add to
    its jobs' kernel_url."""
    ctx = SimpleNamespace(args=SimpleNamespace())
    helpers.prepare_build_for_flavor(ctx, flavor)
    return ctx.args.postfix


def test_install_flavor_is_the_image_lava_jobs_boot(monkeypatch):
    """install --flavor writes the image lava's jobs of the flavor boot
    (round 22: bbb rt installed again for its reruns)."""
    for flavor in ("rt", "nohz", "lazy"):
        ctx, ran = _ctx(monkeypatch, "--dest", "lava", "--flavor", flavor)
        cmd_install.cmd_install(ctx)
        scp = ran[-1]
        image = "bbb-image" + _lava_postfix(flavor)
        assert image == f"bbb-image-{flavor}-v6.12.122-rt27"
        assert f"/a/{image} " in scp


def test_without_describe_both_drop_it(monkeypatch):
    """Outside a git tree both name the image -<flavor> only."""
    ctx, ran = _ctx(monkeypatch, "--dest", "lava", "--flavor", "rt", describe="")
    cmd_install.cmd_install(ctx)
    scp = ran[-1]
    assert _lava_postfix("rt") == "-rt"
    assert "/a/bbb-image-rt " in scp
