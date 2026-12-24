"""Commands shared by the OpenWrt file and adblock deployments."""

import base64
import io
from pathlib import PurePosixPath
from shlex import quote

SYSUPGRADE_CONF = '/etc/sysupgrade.conf'


def private_upload(src, dest, mode, owner=None):
    """Stream through one remote shell so it owns cleanup even on early EOF."""
    # Pyinfra adds a newline to stdin. Base64 preserves binary files and
    # missing final newlines. Keep file data out of argv and the diff.
    data = src.read_bytes()
    payload = io.StringIO(base64.b64encode(data).decode('ascii') + '\n')
    parent = PurePosixPath(dest).parent
    template = parent / '.openwrt-upload-XXXXXX'
    # Keep the new inode private until user, group and mode are final.
    chown = f'chown {quote(owner)} "$stage/data"' if owner else ''
    command = f"""set -eu
mkdir -p {quote(str(parent))}
umask 077
stage=$(mktemp -d {quote(str(template))})
trap 'rm -f "$stage/data"; rmdir "$stage"' EXIT
trap 'exit 1' HUP INT TERM
base64 -d > "$stage/data"
# A truncated stream can still contain a valid base64 prefix.
[ "$(wc -c < "$stage/data")" -eq {len(data)} ]
{chown}
chmod {mode} "$stage/data"
test ! -d {quote(dest)}
mv -f "$stage/data" {quote(dest)}
"""
    return command, payload


def keep_command(dest, config=SYSUPGRADE_CONF):
    """Recheck at execution time in case another operation appended first."""
    return f"""file={quote(config)}
entry={quote(dest)}
if [ -e "$file" ] || [ -L "$file" ]; then
    [ -f "$file" ] || exit 1
    if grep -Fx "$entry" "$file" >/dev/null; then
        exit 0
    elif [ $? -ne 1 ]; then
        exit 1
    fi
    last=$(tail -c 1 "$file") || exit 1
    if [ -n "$last" ]; then echo >> "$file" || exit 1; fi
fi
printf '%s\\n' "$entry" >> "$file"
"""


def ensure_keep(dest):
    from pyinfra.context import host
    from pyinfra.facts.files import FileContents
    from pyinfra.operations import server

    entries = host.get_fact(FileContents, path=SYSUPGRADE_CONF) or []
    if dest in entries:
        host.noop(f'sysupgrade.conf: {dest} already registered')
        return
    server.shell(name=f'sysupgrade.conf: keep {dest}', commands=[keep_command(dest)])
