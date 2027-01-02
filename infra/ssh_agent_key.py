"""Select a single FIDO identity from the router's effective OpenSSH config."""

import os
import subprocess
import sys
from pathlib import Path

from inventory import select_host

FIDO_TYPES = {b'sk-ssh-ed25519@openssh.com', b'sk-ecdsa-sha2-nistp256@openssh.com'}


def agent_key(config, target):
    # Validate the exact alias before OpenSSH evaluates any Match directives.
    select_host(config, target)
    try:
        settings = subprocess.check_output(['ssh', '-G', '-T', target], text=True)
    except FileNotFoundError:
        return ''

    identities = [
        line.removeprefix('identityfile ')
        for line in settings.splitlines()
        if line.startswith('identityfile ')
    ]
    if len(identities) != 1:
        return ''

    key = Path(identities[0]).expanduser()
    public = Path(f'{key}.pub')
    if not key.is_absolute() or not key.is_file() or not public.is_file():
        return ''

    # Paramiko needs an agent for security keys. Leave ordinary keys alone.
    with public.open('rb') as f:
        fields = f.read(64).split(maxsplit=1)
    return str(key) if fields and fields[0] in FIDO_TYPES else ''


if __name__ == '__main__':
    try:
        print(agent_key(os.environ['OPENWRT_CONFIG'], os.environ['OPENWRT_TARGET']))
    except (ValueError, KeyError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f'Cannot select the SSH identity: {exc}')
