"""Router selection and the Makefile entry point need no network."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'infra'))
from inventory import read_data, router_inventory, select_host  # noqa: E402


class InventoryTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='openwrt test ')
        self.addCleanup(tmp.cleanup)
        self.config = Path(tmp.name) / 'chezmoi.toml'
        self.config.write_text("""
[[data.hosts]]
name = 'a'
ssh = 'first'
deploy = 'usr/bin/modem-reset.sh'
backup = true
[data.hosts.openvpn]
password_cmd = 'not for inventory'
[[data.hosts]]
name = 'second'
[data.hosts.adblock]
allow = ['example.org']
""")

    def test_selects_one_alias_and_only_deploy_fields(self):
        self.assertEqual(
            select_host(self.config, 'first'),
            [('first', {'deploy': 'usr/bin/modem-reset.sh'})],
        )
        self.assertEqual(
            select_host(self.config, 'second'),
            [('second', {'adblock_allow': ['example.org']})],
        )
        for target in ('a', 'unknown', '*', '@local', 'openwrt', ''):
            with self.subTest(target=target), self.assertRaises(ValueError):
                select_host(self.config, target)

    def test_backup_destinations_are_unique_only_for_selected_hosts(self):
        first = {'ssh': 'one@router', 'backup': True}
        second = {'ssh': 'two@router', 'backup': False}
        data = {'hosts': [first, second]}
        self.assertEqual(len(router_inventory(data)), 2)
        second['backup'] = True
        with self.assertRaisesRegex(ValueError, 'duplicate backup destination'):
            router_inventory(data)

    def test_qualified_alias_keeps_its_identity(self):
        self.config.write_text('[[data.hosts]]\nssh="alice@router"\n')
        self.assertEqual(
            select_host(self.config, 'alice@router'),
            [('alice@router', {'ssh_user': 'alice', 'ssh_hostname': 'router'})],
        )
        with self.assertRaises(ValueError):
            select_host(self.config, 'router')
        for alias in ('user@', 'user@@router', 'user@-host', 'a@b@router'):
            with self.subTest(alias=alias), self.assertRaises(ValueError):
                router_inventory({'hosts': [{'ssh': alias}]})

    def test_invalid_inventory(self):
        for config in (
            '',
            '[[data.hosts]]\nname="one"\nbackup="false"',
            '[[data.hosts]]\nname="one"\nadblock.allow="example.org"',
            '[[data.hosts]]\nname="@local"',
            '[[data.hosts]]\nname="dup"\n' * 2,
        ):
            self.config.write_text(config)
            with self.assertRaises(ValueError):
                router_inventory(read_data(self.config))

    def test_make_deploy_uses_hosts_beside_selected_inventory(self):
        home = self.config.parent
        source = home / '.config/openwrt-infra/source'
        source.parent.mkdir(parents=True)
        private = home / 'synced'
        private.mkdir()
        (private / 'chezmoi.toml').write_text('[[data.hosts]]\nname="linked"\n')
        source.symlink_to(private, target_is_directory=True)
        fake = home / 'pyinfra'
        # Load the same inventory and group defaults without connecting to SSH.
        fake.write_text("""#!/bin/sh
exec python3 -B - <<'PY'
from pathlib import Path
from runpy import run_path
name, _ = run_path('openwrt.py')['openwrt'][0]
hosts = run_path('group_data/openwrt.py')['openwrt_private_dir']
print((Path(hosts) / name / 'fixture').read_text())
PY
""")
        fake.chmod(0o700)
        env = {'PATH': f'{home}:{os.environ["PATH"]}', 'HOME': str(home)}
        for alias, directory in [('linked', private), ('first', home)]:
            with self.subTest(alias=alias):
                host = directory / 'hosts' / alias
                host.mkdir(parents=True)
                (host / 'fixture').write_text(alias)
                args = ['make', '-s', f'infra.openwrt.{alias}']
                if alias == 'first':
                    args.append(f'OPENWRT_CONFIG={self.config}')
                result = subprocess.check_output(args, cwd=ROOT, env=env, text=True)
                self.assertEqual(result.strip(), alias)

    def test_make_forwards_deploy_and_alias(self):
        fake = self.config.parent / 'pyinfra'
        fake.write_text(
            '#!/bin/sh\n'
            'test -f "$OPENWRT_CONFIG" && test -f "$2" || exit 1\n'
            'echo "$OPENWRT_TARGET $*"\n'
        )
        fake.chmod(0o700)
        env = dict(os.environ, PATH=f'{fake.parent}:{os.environ["PATH"]}')
        args = [
            'make',
            '-s',
            'infra.openwrt.first',
            f'OPENWRT_CONFIG={self.config}',
            'PYINFRA_SSH_KEY=',
            'args=--dry',
        ]
        for deploy in ['openwrt-adblock', 'openwrt-files', '../bad']:
            with self.subTest(deploy=deploy):
                run = subprocess.run(
                    [*args, f'deploy={deploy}'],
                    cwd=ROOT,
                    env=env,
                    text=True,
                    capture_output=True,
                )
                if deploy == '../bad':
                    self.assertNotEqual(run.returncode, 0)
                    self.assertNotIn('openwrt.py', run.stdout)
                else:
                    self.assertEqual(run.returncode, 0, run.stderr)
                    self.assertIn(
                        f'first openwrt.py deploys/{deploy}.py --dry', run.stdout
                    )
