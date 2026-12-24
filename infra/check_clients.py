"""Detect disabled client profiles that chezmoi ignores but clients still read."""

import json
import sys
from pathlib import Path

PROFILES = (
    'scripts/backup-openwrt.conf',
    'scripts/update-openvpn-password.conf',
)


def check_clients(destination, rendered, *, verify):
    # Compare against the actual template selection. Never print the dump,
    # read a profile, or delete an unmanaged override.
    stale = False
    for name in PROFILES:
        path = destination / name
        if name not in rendered and (path.exists() or path.is_symlink()):
            stale = True
            print(f'Inactive profile still present: {path}', file=sys.stderr)
    if stale and verify:
        sys.exit('Review the inactive profiles before using these clients.')


if __name__ == '__main__':
    try:
        rendered = json.load(sys.stdin)
    except json.JSONDecodeError:
        sys.exit('Could not read the rendered client list from chezmoi.')
    check_clients(Path(sys.argv[1]), rendered, verify=sys.argv[2] == 'config.verify')
