"""srt-build install: the image name of a flavor, a failed copy."""

import argparse
from types import SimpleNamespace

from srt_build.commands import cmd_install


def _ctx(monkeypatch, *argv, ret=0):
    ran = []

    def run_cmd(cmd, cwd=None):
        ran.append(" ".join(cmd))
        if cmd[:2] == ["git", "describe"]:
            return (0, "v6.12.122-rt27\n")
        return (ret, "")

    monkeypatch.setattr(cmd_install, "run_cmd", run_cmd)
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
