"""Check rendering and first-run setup with synthetic data in a temporary home."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class RenderTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.config = self.base / 'chezmoi.toml'
        self.xdg = self.base / 'client'
        self.dest = self.xdg / 'openwrt-infra'
        self.xdg.mkdir()
        self.config.write_text((ROOT / 'chezmoi.example.toml').read_text())
        self.make = [
            'make',
            '-s',
            f'OPENWRT_CONFIG={self.config}',
            f'XDG_CONFIG_HOME={self.xdg}',
            f'XDG_STATE_HOME={self.base}/state',
        ]

    def render(self):
        dump = subprocess.check_output(
            [
                'chezmoi',
                '--config',
                self.config,
                '--source',
                ROOT / 'chezmoi',
                '--destination',
                self.dest,
                '--persistent-state',
                self.base / 'test.boltdb',
                'dump',
                '--format',
                'json',
            ]
        )
        self.assertFalse(self.dest.exists())
        return {k: v for k, v in json.loads(dump).items() if v['type'] != 'dir'}

    def test_default_paths_and_xdg(self):
        # A matching profile is absent from status. Check the actual
        # destination without applying any templates.
        vpn = 'scripts/update-openvpn-password.conf'
        contents = self.render()[vpn]['contents']
        private = self.base / 'synced'
        private.mkdir()
        (private / 'chezmoi.toml').write_text(self.config.read_text())
        (private / 'hosts').mkdir()
        for i, override in enumerate((None, '', str(self.xdg))):
            with self.subTest(override=override):
                home = self.base / f'home-{i}'
                home.mkdir()
                xdg = Path(override) if override else home / '.config'
                dest = xdg / 'openwrt-infra'
                profile = dest / vpn
                profile.parent.mkdir(parents=True)
                (dest / 'source').symlink_to(private, target_is_directory=True)
                profile.write_text(contents)
                profile.chmod(0o600)
                env = {'PATH': os.environ['PATH'], 'HOME': str(home)}
                if override is not None:
                    env['XDG_CONFIG_HOME'] = override
                    env['XDG_STATE_HOME'] = ''
                status = subprocess.run(
                    ['make', '-s', 'config.status'],
                    cwd=ROOT,
                    env=env,
                    text=True,
                    check=True,
                    capture_output=True,
                )
                self.assertIn('scripts/backup-openwrt.conf', status.stdout)
                self.assertNotIn(vpn, status.stdout)
                self.assertNotIn('Inactive profile', status.stderr)
                self.assertTrue((home / '.local/state/openwrt-infra').is_dir())
                self.assertTrue((dest / 'source').is_symlink())
                self.assertEqual(
                    set(private.rglob('*')),
                    {private / 'chezmoi.toml', private / 'hosts'},
                )

    def test_first_apply_in_empty_home(self):
        home = self.base / 'new-home'
        private = home / 'custom'
        private.mkdir(parents=True)
        (private / 'chezmoi.toml').write_text("""
[[data.hosts]]
name = "router"
backup = true
[data.backup]
dir = "$HOME/backups"
types = "sysupgrade"
keep = 2
ssh_opts = ""
user_packages_opts = ""
""")
        env = {
            'PATH': os.environ['PATH'],
            'HOME': str(home),
            'OPENWRT_CONFIG': str(private / 'chezmoi.toml'),
        }
        subprocess.run(
            ['make', '-s', 'config.apply', 'config.verify'],
            cwd=ROOT,
            env=env,
            check=True,
            stdout=subprocess.PIPE,
        )
        dest = home / '.config/openwrt-infra'
        self.assertEqual(dest.stat().st_mode & 0o777, 0o700)
        profile = dest / 'scripts/backup-openwrt.conf'
        self.assertEqual(profile.stat().st_mode & 0o777, 0o600)
        self.assertIn('HOSTS="router"', profile.read_text())
        self.assertTrue((home / '.local/state/openwrt-infra/chezmoi.boltdb').is_file())

    def test_example_produces_only_script_profiles(self):
        subprocess.run(
            [*self.make, 'config.check', 'config.status'],
            cwd=ROOT,
            check=True,
            stdout=subprocess.PIPE,
        )
        files = self.render()
        self.assertEqual(
            set(files),
            {'scripts/backup-openwrt.conf', 'scripts/update-openvpn-password.conf'},
        )
        for file in files.values():
            self.assertEqual(file['perm'], 0o600)
            subprocess.run(['sh', '-n'], input=file['contents'], text=True, check=True)
        self.assertIn(
            'HOST="router-example"',
            files['scripts/update-openvpn-password.conf']['contents'],
        )
        self.assertIn(
            'HOSTS="router-example"',
            files['scripts/backup-openwrt.conf']['contents'],
        )
        backup = files['scripts/backup-openwrt.conf']['contents'].splitlines()
        self.assertIn('BACKUP_DIR="$HOME/backups/openwrt"', backup)
        self.assertIn('TYPES="sysupgrade packages user-packages"', backup)
        self.assertIn('KEEP=7', backup)
        self.assertIn('CONNECT_TIMEOUT=5', backup)
        self.assertIn('DOWNLOAD_TIMEOUT=30', backup)
        self.assertIn('SSH_COMMAND_TIMEOUT=3600', backup)

    def test_backup_ssh_command_timeout_is_optional(self):
        example = self.config.read_text()
        for value in ('', 'ssh_command_timeout = 7200'):
            self.config.write_text(example.replace('ssh_command_timeout = 3600', value))
            profile = self.render()['scripts/backup-openwrt.conf']['contents']
            if value:
                self.assertIn('SSH_COMMAND_TIMEOUT=7200', profile.splitlines())
            else:
                self.assertNotIn('SSH_COMMAND_TIMEOUT', profile)

    def test_disabled_clients_report_only_stale_paths_and_block_verify(self):
        self.config.write_text('[[data.hosts]]\nssh="router"\n')
        self.dest.mkdir(mode=0o700)
        files = (
            'scripts/backup-openwrt.conf',
            'scripts/update-openvpn-password.conf',
        )
        for name in files:
            profile = self.dest / name
            profile.parent.mkdir(exist_ok=True)
            if name == 'scripts/update-openvpn-password.conf':
                profile.symlink_to('missing')
            else:
                profile.write_text('private fixture contents')
        (self.dest / 'unrelated.conf').touch()
        for target in ('config.status', 'config.verify'):
            run = subprocess.run(
                [*self.make, target], cwd=ROOT, capture_output=True, text=True
            )
            with self.subTest(target=target):
                self.assertEqual(
                    run.returncode == 0, target == 'config.status', run.stderr
                )
                for name in files:
                    self.assertIn(name, run.stderr)
                    self.assertTrue(os.path.lexists(self.dest / name))
                self.assertNotIn('private fixture contents', run.stdout + run.stderr)
                self.assertNotIn('unrelated.conf', run.stderr)

    def test_vpn_values_are_shell_literals(self):
        username = 'sales$HOME \'name\' "quoted" \\path `echo bad` $(echo bad)'
        iface = 'vpn$X'
        example = self.config.read_text()
        example = example.replace(
            'username = "example"', 'username = ' + json.dumps(username)
        )
        self.config.write_text(
            example.replace('iface = "vpn"', 'iface = ' + json.dumps(iface))
        )
        profile = self.render()['scripts/update-openvpn-password.conf']
        script = profile['contents'] + '\nprintf "%s|%s" "$IFACE" "$USERNAME"'
        self.assertEqual(
            subprocess.check_output(
                ['sh', '-ec', script], text=True, env={'PATH': os.defpath}
            ),
            iface + '|' + username,
        )

    def test_vpn_commands_are_shell_literals_and_zero_wait_is_preserved(self):
        command = '''passp show "Team VPN" 'user' "$HOME" "$(printf expanded)"'''
        example = self.config.read_text()
        example = example.replace('"passp show vpn/example"', json.dumps(command))
        for setting, expected in (('', '30'), ('wait = 0', '0'), ('wait = 15', '15')):
            self.config.write_text(example.replace('wait = 30', setting))
            with self.subTest(setting=setting):
                # Only load synthetic profiles. Do not execute PASSWORD_CMD.
                profile = self.render()['scripts/update-openvpn-password.conf']
                script = (
                    profile['contents'] + '\nprintf "%s|%s" "$PASSWORD_CMD" "$WAIT"'
                )
                value = subprocess.check_output(
                    ['sh', '-ec', script], text=True, env={'PATH': os.defpath}
                )
                self.assertEqual(value, command + '|' + expected)

    def test_selected_clients_agree_on_alias_fallback(self):
        example = self.config.read_text()
        for omitted, alias in (
            ('name = "router"', 'router-example'),
            ('ssh = "router-example"', 'router'),
            ('', 'router-example'),
        ):
            with self.subTest(omitted=omitted):
                self.config.write_text(example.replace(omitted, ''))
                files = self.render()
                for name, key in (
                    ('scripts/backup-openwrt.conf', 'HOSTS'),
                    ('scripts/update-openvpn-password.conf', 'HOST'),
                ):
                    self.assertIn(f'{key}="{alias}"', files[name]['contents'])

    def test_optional_clients_and_backup_selection(self):
        self.config.write_text("""
[[data.hosts]]
name = "skip"
[[data.hosts]]
name = "included"
backup = true
[data.backup]
dir = "$HOME/backups"
types = "sysupgrade"
keep = 7
ssh_opts = ""
user_packages_opts = ""
""")
        files = self.render()
        self.assertEqual(list(files), ['scripts/backup-openwrt.conf'])
        self.assertIn('HOSTS="included"', next(iter(files.values()))['contents'])

    def test_backup_selection_and_shared_settings_are_separate(self):
        for selected, configured in ((True, False), (False, True), (True, True)):
            with self.subTest(selected=selected, configured=configured):
                config = (
                    '[[data.hosts]]\nname = "router"\nbackup = '
                    + str(selected).lower()
                    + '\n'
                )
                if configured:
                    config += """
[data.backup]
dir = "$HOME/custom backups"
types = "overlay"
keep = 0
ssh_opts = ""
user_packages_opts = ""
"""
                self.config.write_text(config)
                subprocess.run(
                    [*self.make, 'config.check'],
                    cwd=ROOT,
                    check=True,
                    capture_output=True,
                )
                files = self.render()
                if not (selected and configured):
                    self.assertFalse(files)
                    continue
                backup = files['scripts/backup-openwrt.conf']['contents'].splitlines()
                self.assertIn('BACKUP_DIR="$HOME/custom backups"', backup)
                self.assertIn('TYPES="overlay"', backup)
                self.assertIn('KEEP=0', backup)

    def test_rejects_global_backup_flag(self):
        self.config.write_text(
            '[data]\nbackup = true\n[[data.hosts]]\nname = "router"\n'
        )
        result = subprocess.run(
            [*self.make, 'config.check'], cwd=ROOT, capture_output=True, text=True
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('expected a [data.backup] table', result.stderr)

    def test_rejects_invalid_backup_keep(self):
        example = self.config.read_text()
        for value in ('-1', 'true', '1.5', '"7"', '"invalid"'):
            with self.subTest(value=value):
                self.config.write_text(example.replace('keep = 7', f'keep = {value}'))
                result = subprocess.run(
                    [*self.make, 'config.check'],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    'data.backup.keep must be a nonnegative integer', result.stderr
                )

    def test_rejects_invalid_backup_timeouts(self):
        for setting in (
            'connect_timeout = 0',
            'download_timeout = -1',
            'download_timeout = true',
            'ssh_command_timeout = -1',
            'ssh_command_timeout = true',
            'ssh_command_timeout = 0',
        ):
            with self.subTest(setting=setting):
                self.config.write_text(
                    '[[data.hosts]]\nname = "router"\n[data.backup]\n' + setting
                )
                result = subprocess.run(
                    [*self.make, 'config.check'],
                    cwd=ROOT,
                    capture_output=True,
                    text=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('positive integer', result.stderr)

    def test_rejects_ambiguous_openvpn(self):
        self.config.write_text("""
[[data.hosts]]
name = "one"
openvpn = { iface = "vpn1" }
[[data.hosts]]
name = "two"
openvpn = { iface = "vpn2" }
""")
        run = subprocess.run(
            [*self.make, 'config.check'], cwd=ROOT, capture_output=True, text=True
        )
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('Select only one OpenVPN router', run.stderr)
        self.assertFalse(self.dest.exists())


if __name__ == '__main__':
    unittest.main()
