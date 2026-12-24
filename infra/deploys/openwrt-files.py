"""Device files for an OpenWrt host: scripts, hotplug hooks, sysctl, nftables.

The host's `deploy` string in [[data.hosts]] keeps the format of the
retired deploy.sh, one entry per pattern:
`<file|glob>[:mode[:user[:group]]][@boot][@keep]`, globs relative to
files/openwrt/ (openwrt_files_dir in the group data). Public files must be
in subdirectories mirroring the device root (usr/bin/x -> /usr/bin/x,
etc/sysctl.d/x -> /etc/sysctl.d/x). Without :mode the local executable bit
decides (755, else 644). User and group, as in chown, are left alone when
empty or absent (`etc/x:640::nutmon` sets the group only). @boot puts the
remote path into /etc/rc.local before the final `exit 0`, @keep into
/etc/sysupgrade.conf so sysupgrade keeps the file.

Whole private files (never in a repo) come from a second tree,
<openwrt_private_dir>/<host>/, mirrored onto the device root with
@keep implied. Private files use 600, executables use 700. Symlinks and
Syncthing metadata are skipped.

Fail before deployment if a host has neither a deploy map nor private files.
A missing map could otherwise let sysupgrade discard files silently.

A changed sysctl.d file is applied with /etc/init.d/sysctl restart. Scripts
and hotplug hooks run on their own events.
"""

import shlex
from pathlib import Path

from pyinfra.api import OperationError, StringCommand, operation
from pyinfra.api.util import get_file_sha256
from pyinfra.context import host
from pyinfra.facts.files import File, FileContents, Sha256File
from pyinfra.operations import files, server

from file_plan import plan_files
from router_files import ensure_keep, private_upload

RC_LOCAL = '/etc/rc.local'


def ensure_startup(dest):
    """rc.local line before the final `exit 0`, appended when there is none."""
    lines = host.get_fact(FileContents, path=RC_LOCAL) or []
    if dest in lines:
        host.noop(f'rc.local: {dest} already registered')
        return
    cmd = shlex.quote(dest)
    server.shell(
        name=f'rc.local: start {dest}',
        commands=[
            (
                f'if grep -q "^exit 0" {RC_LOCAL} 2>/dev/null; then '
                f"awk -v c={cmd} '!d && /^exit 0/ {{ print c; d=1 }} {{ print }}' "
                f'{RC_LOCAL} > {RC_LOCAL}.tmp && cat {RC_LOCAL}.tmp > {RC_LOCAL} '
                f'&& rm -f {RC_LOCAL}.tmp; '
                f'else echo {cmd} >> {RC_LOCAL}; fi'
            )
        ],
    )


@operation()
def put_private(src, dest, mode):
    """Never include private content in the pyinfra diff."""
    current = host.get_fact(File, path=dest)
    if current is False:
        raise OperationError(f'not a regular file: {dest}')
    if current and host.get_fact(Sha256File, path=dest) == get_file_sha256(src):
        if current['mode'] != int(mode):
            yield f'chmod {mode} {shlex.quote(dest)}'
        return

    owner = f'{current["user"]}:{current["group"]}' if current else None
    command, payload = private_upload(Path(src), dest, mode, owner)
    yield StringCommand(command, _stdin=payload, _get_pty=False)


planned = plan_files(host.name, host.data)
private_dir = Path(host.data.openwrt_private_dir).expanduser() / host.name

sysctl_changed = []
for src, dest, mode, user, group, boot, keep in planned:
    if src.is_relative_to(private_dir):
        put = put_private(
            name=f'private file: {dest}', src=str(src), dest=dest, mode=mode
        )
    else:
        put = files.put(
            name=f'file: {dest}',
            src=str(src),
            dest=dest,
            user=user,
            group=group,
            mode=mode,
        )
    if dest.startswith('/etc/sysctl.d/'):
        sysctl_changed.append(put)
    if boot:
        ensure_startup(dest)
    if keep:
        ensure_keep(dest)

if sysctl_changed:
    server.shell(
        name='sysctl: apply changed settings',
        commands=['/etc/init.d/sysctl restart'],
        _if=lambda: any(op.changed for op in sysctl_changed),
    )
