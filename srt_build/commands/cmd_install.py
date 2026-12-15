"""Install command - install kernel to destination.

  srt-build install bbb --dest lava --flavor rt

puts the kernel built last for the board where lava's jobs of that
flavor boot it: the image name gets -<flavor>-<git describe> as `lava`
and `round start` install it (e.g. bbb-image-rt-v6.12.122-rt27). Build
that flavor first (config --flavor, build): the board's build
directory holds the flavor built last.
"""

from ..core import run_cmd


def add_parser(subparser):
    """Add install command parser."""
    ipsg = subparser.add_parser("install")
    ipsg.add_argument("machine", help="Target machine")
    ipsg.add_argument("--dest")
    ipsg.add_argument(
        "--flavor",
        dest="install_flavor",
        metavar="FLAVOR",
        help="name the image for this flavor and the kernel tree's git "
        "describe, as lava does (e.g. rt)",
    )
    ipsg.set_defaults(func=cmd_install)
    return ipsg


def flavor_postfix(flavor):
    """-<flavor>-<git describe of the kernel tree>, the image name's
    end `lava` installs and its jobs boot (helpers.prepare_build_for_flavor)."""
    postfix = "-" + flavor
    res, ref = run_cmd(["git", "describe"])
    if not res:
        postfix += "-" + ref.strip()
    return postfix


def cmd_install(ctx):
    """Install kernel to specified destination. Returns the exit code
    of the install command: not 0 when a copy failed."""
    dest = "default"
    if ctx.args.dest:
        dest = ctx.args.dest
    postfix = getattr(ctx.args, "postfix", "") or ""  # lava, round start
    flavor = getattr(ctx.args, "install_flavor", None)  # the install command
    if flavor:
        postfix = flavor_postfix(flavor)
    cmd = ctx.install[dest]
    cmd = cmd.format(postfix)
    ret, _ = run_cmd(cmd.split(), cwd=ctx.build_path)
    return ret
