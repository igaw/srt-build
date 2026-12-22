User Guide
==========

Installation
------------

srt-build runs from its checkout, with the system's ``python3`` (3.12 or
newer) and its Jinja2 and PyYAML, e.g. the distribution's packages
(``python3-jinja2`` and ``python3-pyyaml``, or ``python-jinja`` and
``python-yaml``):

.. code-block:: console

  $ git clone https://github.com/igaw/srt-build.git ~/srt-build
  $ ln -s ~/srt-build/srt-build ~/.local/bin/srt-build

Run it as ``srt-build`` in the kernel tree of the release to test.

Prerequisites
-------------

- A LAVA server with the boards, and a lavacli identity for it in
  ``~/.config/lavacli.yaml`` (identity ``default``): srt-build finds LAVA's
  REST and XML-RPC API through it.
- lavacli, which submits the jobs of ``lava`` and ``round start``:
  ``pipx install lavacli``. After a Python upgrade of the distribution a
  lavacli installed with pip may no longer run (``No module named
  'lavacli'``): ``pipx reinstall lavacli`` or ``python3 -m pip install
  --user lavacli``. srt-build checks that it runs before it builds.
- The cross compilers of the boards (``CROSS_COMPILE`` in ``config.yml``,
  e.g. ``arm-linux-gnu-``) and what a kernel build needs.
- ssh access to where the boards boot their kernels from (the ``install``
  commands of the boards in ``config.yml``) and to the LAVA server, whose
  free disk srt-build checks before a round.
- An Artifactorial instance for the result files the tests upload, its
  token as ``artifactorial_token`` in a board file or
  ``artifactorial-token`` in ``system_config``.
- For the dashboards: VictoriaMetrics behind vmauth, configured in
  ``~/.config/srt-build/metrics.yml`` (``url``, ``username``,
  ``password``).

Configuration
-------------

srt-build reads the first ``config.yml`` it finds: the one of the
checkout, then the current directory's, then
``~/.config/srt-build/config.yml``. It describes

``kernel_config``
    the configuration fragments (``configs/``) of each flavor;
``flavors``
    flavors which boot another flavor's kernel or add kernel arguments
    (``rt-isolcpus`` boots the ``rt`` kernel with isolated CPUs), and the
    tests a flavor runs in one boot (``combined``);
``machine_config``
    the boards: architecture, defconfig, image, command line, how to
    install the kernel, the flavors a board can't build;
``rounds``
    what a release round submits: the boards and a ``lava`` command per
    entry of ``submissions``, and how long test rounds are kept;
``system_config``
    local settings: the round archive (``round-archive``, default
    ``~/.local/share/srt-build/rounds``), the build directories, and
    ``lava-identity``, ``lava-api``, ``lava-ssh``, ``metrics-config`` to
    override where LAVA and VictoriaMetrics are found.

The repository is public: lab host names, addresses, tokens and
passwords stay in ``~/.config``, never in the checkout.

Build hosts
-----------

``round start`` can build the kernels on other machines, several at a
time. They are listed in ``~/.config/srt-build/builders.yml``:

.. code-block:: yaml

  builders:
    - host: root@builder.lan   # for ssh, by key
      parallel: 2              # kernels at a time (default 1)
      jobs: 10                 # make -j of each (default: its CPUs)
      dir: /srv/srt-build      # the default
    - host: local              # this machine too
      jobs: 8                  # its dir: ~/.cache/srt-build

A build host needs ssh, git and podman, and about 20 GB in ``dir``. It
gets the kernel tree's commits and tags (all of them the first time,
which takes some minutes, then what is new) and this srt-build, and
builds in a container with Fedora's compilers
(``contrib/builder/Containerfile``). The kernels come back and are
installed from here, so a build host needs no access to the lab.

``host: local`` lets this machine build along with the others: in the same
container, without ssh, at the lowest priority. It needs podman and the
space in ``dir`` too. List it last: the first build host's compilers are
the ones the others must have.

A build host that is off is left out. With none left, with changes in the
kernel tree that aren't committed, or with ``--local`` the kernels are
built on this machine as before. All build hosts of a round must have the
same compiler versions; ``round.yaml`` keeps them (``toolchain``).

Checking kernel configs
-----------------------

.. code-block:: console

  $ srt-build config c2d --check

configures every flavor of the board in a scratch directory and shows
what it ends up as (preemption model, PREEMPT_RT, PREEMPT_DYNAMIC, SMP,
tick mode, HZ), plus every value a fragment requests that isn't in the
final config: renamed or removed symbols, and dependencies the
architecture doesn't meet.
