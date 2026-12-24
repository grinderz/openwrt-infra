"""Read only router deployment fields from the standalone chezmoi config."""

import re
import sys
import tomllib
from pathlib import Path


def read_data(config):
    with Path(config).expanduser().open('rb') as f:
        return tomllib.load(f).get('data', {})


def router_inventory(settings):
    routers = settings.get('hosts', [])
    if not isinstance(routers, list) or not routers:
        raise ValueError('expected at least one [[data.hosts]] entry')

    hosts = {}
    backup_names = set()
    for router in routers:
        if not isinstance(router.get('backup', False), bool):
            raise ValueError('backup must be a boolean')
        alias = router.get('ssh') or router['name']
        component = r'[A-Za-z0-9_][A-Za-z0-9_.-]*'
        if not isinstance(alias, str) or not re.fullmatch(
            rf'(?:{component}@)?{component}', alias
        ):
            raise ValueError('expected an SSH alias, not a group, pattern or connector')
        if alias in hosts:
            raise ValueError('duplicate OpenWrt SSH alias')
        if router.get('backup'):
            name = alias.split('@', 1)[-1]
            if name in backup_names:
                raise ValueError('duplicate backup destination after removing SSH user')
            backup_names.add(name)
        data = {}
        # Keep the full alias as the inventory key and private directory.
        # Paramiko expects the optional SSH user separately.
        if '@' in alias:
            data['ssh_user'], data['ssh_hostname'] = alias.split('@')
        if 'deploy' in router:
            data['deploy'] = router['deploy']
        if 'adblock' in router:
            allow = router['adblock'].get('allow', [])
            if not isinstance(allow, list) or not all(
                isinstance(e, str) for e in allow
            ):
                raise ValueError('adblock.allow must be a list of strings')
            data['adblock_allow'] = allow
        hosts[alias] = data
    return hosts


def select_host(config, target):
    hosts = router_inventory(read_data(config))
    if target not in hosts:
        raise ValueError('select one SSH alias from [[data.hosts]]')
    return [(target, hosts[target])]


def check_config(config):
    data = read_data(config)
    hosts = router_inventory(data)
    backup = data.get('backup', {})
    if not isinstance(backup, dict):
        raise ValueError('expected a [data.backup] table')
    if 'keep' in backup and (type(backup['keep']) is not int or backup['keep'] < 0):
        raise ValueError('data.backup.keep must be a nonnegative integer')
    for key in ('connect_timeout', 'download_timeout', 'ssh_command_timeout'):
        if key in backup and (type(backup[key]) is not int or backup[key] <= 0):
            raise ValueError(f'data.backup.{key} must be a positive integer')
    print(f'Validated {len(hosts)} router(s)')


if __name__ == '__main__':
    try:
        check_config(sys.argv[1])
    except (ValueError, KeyError, OSError) as exc:
        sys.exit(f'Invalid OpenWrt config: {exc}')
