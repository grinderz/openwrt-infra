"""Offline checks for the OpenWrt upload plan."""

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'infra'))
from file_plan import plan_files
from inventory import read_data
from router_files import keep_command, private_upload


class FilePlanTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.public = self.root / 'files'
        self.private = self.root / 'hosts/router'
        self.data = SimpleNamespace(
            deploy='',
            openwrt_files_dir=self.public,
            openwrt_private_dir=self.private.parent,
        )

    def add(self, path, mode=0o644):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.touch()
        path.chmod(mode)

    def test_map(self):
        self.add(self.public / 'usr/bin/patch.sh', 0o755)
        self.add(self.public / 'etc/hook.d/01-test')
        self.add(self.public / 'etc/hook.d/02-test', 0o755)
        self.add(self.public / 'etc/nut/test.conf')
        self.data.deploy = (
            'usr/bin/patch.sh@boot@keep etc/hook.d/*:0750:root:nut@keep@boot '
            'etc/nut/test.conf:640::nutmon'
        )
        self.assertEqual(
            [row[1:] for row in plan_files('router', self.data)],
            [
                ('/usr/bin/patch.sh', '755', None, None, True, True),
                ('/etc/hook.d/01-test', '0750', 'root', 'nut', True, True),
                ('/etc/hook.d/02-test', '0750', 'root', 'nut', True, True),
                ('/etc/nut/test.conf', '640', None, 'nutmon', False, False),
            ],
        )

    def test_example_uses_shipped_files(self):
        root = Path(__file__).resolve().parents[1]
        router = read_data(root / 'chezmoi.example.toml')['hosts'][0]
        self.data.openwrt_files_dir = root / 'infra/files/openwrt'
        self.data.deploy = router['deploy']
        plan = plan_files(router['ssh'], self.data)
        self.assertIn(('/usr/bin/modem-reset.sh', '755'), [row[1:3] for row in plan])

    def test_script_globs_are_relative_to_the_router_root(self):
        self.add(self.public / 'usr/bin/hook.sh', 0o755)
        self.add(self.public / 'etc/hotplug.d/iface/other.sh')
        self.data.deploy = 'usr/bin/*.sh'
        self.assertEqual(
            [row[1] for row in plan_files('router', self.data)], ['/usr/bin/hook.sh']
        )
        self.data.deploy = 'hook.sh'
        with self.assertRaisesRegex(ValueError, 'no files match'):
            plan_files('router', self.data)

    def test_stale_top_level_script_cannot_land_in_router_root(self):
        self.add(self.public / 'hook.sh', 0o755)
        for pattern in ('hook.sh', '**/*'):
            with (
                self.subTest(pattern=pattern),
                self.assertRaisesRegex(
                    ValueError, 'public file needs a router directory'
                ),
            ):
                self.data.deploy = pattern
                plan_files('router', self.data)

    def test_private_files_follow_public_and_stay_host_specific(self):
        self.add(self.public / 'etc/main')
        self.data.deploy = 'etc/main'
        self.add(self.private / 'etc/config/wireless')
        self.add(self.private / 'bin/init', 0o755)
        self.add(self.private.parent / 'other/etc/private')
        self.assertEqual(
            [row[1:] for row in plan_files('router', self.data)],
            [
                ('/etc/main', '644', None, None, False, False),
                ('/bin/init', '700', None, None, False, True),
                ('/etc/config/wireless', '600', None, None, False, True),
            ],
        )

    def test_overlapping_private_and_public_files(self):
        self.data.deploy = 'etc/main'
        self.add(self.public / 'etc/main')
        self.add(self.private / 'etc/main')
        (self.private / 'etc/main').write_text('private content')
        with self.assertRaises(ValueError) as error:
            plan_files('router', self.data)
        self.assertEqual(
            str(error.exception), 'duplicate deployment destination: /etc/main'
        )

    def test_overlapping_public_rules_report_the_router_path(self):
        self.add(self.public / 'usr/bin/hook.sh')
        self.data.deploy = 'usr/bin/*.sh usr/bin/hook.sh:0750@boot'
        with self.assertRaises(ValueError) as error:
            plan_files('router', self.data)
        self.assertEqual(
            str(error.exception), 'duplicate deployment destination: /usr/bin/hook.sh'
        )

    def test_public_file_blocks_a_nested_private_destination(self):
        self.add(self.public / 'usr/bin/hook')
        self.data.deploy = 'usr/bin/hook'
        self.add(self.private / 'usr/bin/hook/conf/main')
        with self.assertRaises(ValueError) as error:
            plan_files('router', self.data)
        self.assertEqual(
            str(error.exception),
            'deployment destination conflict: /usr/bin/hook is a file and a parent '
            'of /usr/bin/hook/conf/main',
        )

    def test_private_file_blocks_a_previously_planned_public_child(self):
        self.add(self.public / 'etc/service/main')
        self.data.deploy = 'etc/service/main'
        self.add(self.private / 'etc/service')
        with self.assertRaises(ValueError) as error:
            plan_files('router', self.data)
        self.assertEqual(
            str(error.exception),
            'deployment destination conflict: /etc/service is a file and a parent '
            'of /etc/service/main',
        )

    def test_shared_name_prefix_is_not_a_parent(self):
        self.add(self.public / 'etc/service')
        self.data.deploy = 'etc/service'
        self.add(self.private / 'etc/service.d/main')
        self.assertEqual(
            [row[1] for row in plan_files('router', self.data)],
            ['/etc/service', '/etc/service.d/main'],
        )

    def test_sync_metadata_and_links(self):
        self.add(self.private / 'etc/main')
        for path in (
            '.stfolder/marker',
            '.stignore',
            '.stversions/etc/main',
            'etc/.syncthing.main.tmp',
            'etc/~syncthing~main.tmp',
            'etc/main.sync-conflict-20260101-000000-ABCDEFG',
        ):
            self.add(self.private / path)
        (self.private / 'filelink').symlink_to('etc/main')
        (self.private / 'dirlink').symlink_to('etc')
        self.assertEqual(
            [row[1] for row in plan_files('router', self.data)], ['/etc/main']
        )
        (self.private.parent / 'alias').symlink_to('router')
        with self.assertRaisesRegex(ValueError, 'nothing to deploy'):
            plan_files('alias', self.data)

    def test_rejects_multiline_private_paths(self):
        self.add(self.private / 'etc/config\nother')
        with self.assertRaisesRegex(ValueError, 'one line'):
            plan_files('router', self.data)

    def test_invalid_maps_and_hosts(self):
        self.add(self.public / 'etc/main')
        (self.public / 'link').symlink_to('etc')
        for entry in (
            '',
            'etc/missing',
            'link/*',
            '../files/etc/main',
            '/etc/main',
            'etc/main:985',
            'etc/main:42',
            'etc/main:644:a:b:c',
        ):
            with self.subTest(entry=entry), self.assertRaises(ValueError):
                self.data.deploy = entry
                plan_files('router', self.data)
        self.data.deploy = 'etc/main'
        for name in ('', '.', '..', '../other', '/root', 'nested/other'):
            with self.subTest(name=name), self.assertRaises(ValueError):
                plan_files(name, self.data)


class RouterCommandsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="router's files ")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_private_upload_preserves_bytes_and_mode(self):
        src = self.root / 'src'
        dest = self.root / 'etc/config/vpn'
        for mode, data in (
            ('600', b'private\x00data\xff'),
            ('700', b'x\ny'),
            ('600', b''),
        ):
            with self.subTest(mode=mode, data=data):
                src.write_bytes(data)
                script, payload = private_upload(src, str(dest), mode)
                self.assertNotIn('private', script)
                subprocess.run(
                    ['sh', '-c', script], input=payload.read(), text=True, check=True
                )
                self.assertEqual(dest.read_bytes(), data)
                self.assertEqual(dest.stat().st_mode & 0o777, int(mode, 8))
                self.assertFalse(list(dest.parent.glob('.openwrt-upload-*')))

    def test_private_replacement_preserves_owner_before_rename(self):
        src = self.root / 'src'
        src.write_text('new')
        dest = self.root / 'config'
        dest.write_text('old')
        script, payload = private_upload(src, str(dest), '600', 'service:group')
        script = 'chown() { echo "$1"; return 1; }\n' + script
        result = subprocess.run(
            ['sh', '-c', script], input=payload.read(), text=True, capture_output=True
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout.strip(), 'service:group')
        self.assertEqual(dest.read_text(), 'old')
        self.assertFalse(list(self.root.glob('.openwrt-upload-*')))

    def test_interrupted_upload_cleans_only_its_own_staging_directory(self):
        src = self.root / 'src'
        src.write_bytes(b'abcdef')
        dest = self.root / 'vpn'
        dest.write_text('old')
        other = self.root / '.openwrt-upload-concurrent'
        other.mkdir()
        (other / 'data').write_text('other')
        script, payload = private_upload(src, str(dest), '600')
        for prefix, data in (
            ('', 'YWJj\n'),  # valid encoding of the first three bytes
            ('', ''),
            ('mv() { return 1; }\n', payload.getvalue()),
        ):
            with self.subTest(prefix=prefix, data=data):
                result = subprocess.run(
                    ['sh', '-c', prefix + script],
                    input=data,
                    text=True,
                    capture_output=True,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(dest.read_text(), 'old')
                self.assertEqual(list(self.root.glob('.openwrt-upload-*')), [other])
                self.assertEqual((other / 'data').read_text(), 'other')

    def test_keep_matches_only_whole_lines(self):
        config = self.root / 'sysupgrade.conf'
        path = "/etc/adblock/router's.config"
        for initial in (None, '', '# ' + path + '\n', path + '.old', path, path + '\n'):
            with self.subTest(initial=initial):
                if initial is not None:
                    config.write_text(initial)
                for _ in range(2):
                    subprocess.run(
                        ['sh', '-c', keep_command(path, str(config))], check=True
                    )
                before = (initial or '').splitlines()
                self.assertEqual(
                    config.read_text().splitlines(),
                    before if path in before else [*before, path],
                )

    def test_keep_aborts_on_read_error(self):
        config = self.root / 'sysupgrade.conf'
        config.write_text('previous')
        script = 'grep() { return 2; }\n' + keep_command('/etc/other', str(config))
        result = subprocess.run(['sh', '-c', script])
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(config.read_text(), 'previous')
