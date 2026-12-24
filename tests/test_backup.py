"""Exercise the backup command with two synthetic routers and no network."""

import base64
import fcntl
import gzip
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import termios
import tty
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

SSH = """
case " $* " in
    *" first "*) host=first ;;
    *" second "*) host=second ;;
    *) exit 2 ;;
esac
case "$*" in
    *openwrt_release*)
        echo "metadata $host $*" >> "$LOG"
        echo "25.12.6 test/$host"
        echo "vendor,$host" ;;
    *" true")
        echo "probe $host $*" >> "$LOG"
        [ "$FAIL" != "$host/ssh" ] || exit 255 ;;
    *)
        echo "backup $host $*" >> "$LOG"
        case "$FAIL/$host" in
            hang/second)
                case "$*" in *BASELINE_B64=*) echo partial; exec sleep 15 ;; esac ;;
            deadline-*/first|mtd-retry/first)
                case "$*" in
                    *"cat /proc/mtd") echo 'mtd0: 00040000 00020000 "boot"'; exit 0 ;;
                    *"cat /proc/partitions") echo '179 0 65536 mmcblk0'; exit 0 ;;
                    *"command -v nanddump") exit 0 ;;
                    *"uevent"*) step=names ;;
                    *"of=/dev/null"*) step=probe ;;
                    *) step=dump ;;
                esac
                echo "step $step" >> "$LOG"
                case "$FAIL" in
                    "deadline-$step-"*) exit "${FAIL##*-}" ;;
                    mtd-retry)
                        if [ ! -f "$HOME/tried" ]; then touch "$HOME/tried"; exit 255; fi
                        echo partition ;;
                esac
                exit 0 ;;
            emmc-retry/first|emmc-fail/first)
                case "$*" in
                    *"cat /proc/partitions")
                        echo '179 0 65536 mmcblk0'
                        echo '179 1 4096 mmcblk0p1' ;;
                    *"uevent"*) echo 'mmcblk0p1 boot' ;;
                    *"of=/dev/null"*) exit 0 ;;
                    *"dd if=/dev/mmcblk0 "*) printf table | gzip -c ;;
                    *"dd if=/dev/mmcblk0p1 "*)
                        # SSH succeeds even when the gzip trailer is missing.
                        if [ "$FAIL" = emmc-retry ] && [ -f "$HOME/tried" ]; then
                            printf partition | gzip -c
                        else
                            touch "$HOME/tried"
                            cat "$HOME/truncated.gz"
                        fi ;;
                    *) exit 2 ;;
                esac
                exit 0 ;;
            raw/first)
                case "$*" in
                    *"cat /proc/mtd") echo 'mtd0: 00040000 00020000 "boot"' ;;
                    *"cat /proc/partitions") echo '179 0 65536 mmcblk0' ;;
                    *"uevent"*|*"of=/dev/null"*|*"command -v nanddump") exit 0 ;;
                    *) echo partial; kill -TERM "$BACKUP_PID"; exit 1 ;;
                esac
                exit 0 ;;
            conflict/second)
                mkdir -p "$HOME/backups/first/first-packages-20261222-000000.txt" ;;
            empty/second) exit 0 ;;
            disconnect/second) echo partial; exit 255 ;;
            last-type/second)
                case "$*" in *BASELINE_B64=*) echo partial; exit 255 ;; esac ;;
            interrupt/second) kill -TERM "$BACKUP_PID"; exit 1 ;;
        esac
        echo "installed-$host" ;;
esac
"""

PACKAGE_SSH = r"""
case "$*" in
    *" true") exit 0 ;;
    *" BASELINE_B64="*) ;;
    *) exit 2 ;;
esac
for arg do remote=$arg; done
sed -e 's@^STATUS=.*@STATUS=$HOME/live@' \
    -e 's@^ROM_STATUS=.*@ROM_STATUS=$HOME/rom@' \
    -e 's@^APK_DB=.*@APK_DB=$HOME/live@' \
    -e 's@^ROM_APK_DB=.*@ROM_APK_DB=$HOME/rom@' \
    -e 's@/bin/opkg@"$HOME/remote/opkg"@g' \
    -e 's@/etc/board.json@"$HOME/board.json"@g' \
    -e 's@/etc/openwrt_release@"$HOME/openwrt_release"@g' > "$HOME/remote.sh"
export PATH="$HOME/remote:$PATH" TMPDIR="$HOME/scratch"
exec sh -c "$remote" < "$HOME/remote.sh"
"""

CURL = """
echo "curl $*" >> "$LOG"
case "$*" in
    *targets/test/second/*) host=second ;;
    *) host=first ;;
esac
case "$FAIL/$*" in
    empty-manifest/*.manifest|empty-profiles/*profiles.json) echo '  '; exit 0 ;;
    bad-json/*profiles.json) echo '{'; exit 0 ;;
    html/*.manifest) echo '<html>captive portal</html>'; exit 0 ;;
    mixed/*.manifest) echo "base - 1"; echo "malformed"; exit 0 ;;
    bad-devices/*profiles.json)
        echo '{"profiles":{"wrong":{"supported_devices":"vendor,first-more"}}}'; exit 0 ;;
    bad-packages/*profiles.json)
        echo '{"profiles":{"router":{"supported_devices":["vendor,first"],"device_packages":[true,1]}}}'; exit 0 ;;
    custom-other/*profiles.json)
        echo '{"profiles":{"other":{"supported_devices":["vendor,other"]}}}'; exit 0 ;;
    no-packages/*profiles.json)
        echo '{"profiles":{"router":{"supported_devices":["vendor,first"]}}}'; exit 0 ;;
    custom-board/*profiles.json) echo '{"profiles":{}}'; exit 0 ;;
esac
case "$*" in
    *.manifest*) echo "base-$host - 1"; echo "drop - 1"; kind=manifest ;;
    *profiles.json*)
        echo '{"profiles":{"router":{"device_packages":["extra","-drop"],
            "supported_devices":["vendor,'"$host"'"]}}}'
        kind=profiles ;;
    *) exit 2 ;;
esac
# A timeout may leave nonempty output. It must still abort the entire run.
if [ "$FAIL" = "$host/$kind" ]; then exit 28; fi
"""


class BackupTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.log = self.home / 'calls'
        self.backups = self.home / 'backups'
        self.config = self.home / 'backup.conf'
        for name, body in [
            ('ssh', SSH),
            ('curl', CURL),
            ('wget', 'echo wget >> "$LOG"; exit 1'),
        ]:
            tool = self.home / name
            tool.write_text('#!/bin/sh\nset -eu\n' + body)
            tool.chmod(0o700)

    def invoke(self, *args, fail='', options='-m time+rom-manifest', settings=''):
        self.log.write_text('')
        self.config.write_text(
            # The SSH stub's direct parent is now GNU timeout.
            'export BACKUP_PID=$$\n'
            'HOSTS="first second"\nBACKUP_DIR="$HOME/backups"\nKEEP=1\n'
            'TYPES="packages user-packages"\n'
            f'USER_PACKAGES_OPTS="{options}"\n{settings}\n'
        )
        result = subprocess.run(
            [ROOT / 'backup-openwrt.sh', '-c', self.config, *args],
            cwd=self.home,
            env=dict(
                HOME=str(self.home),
                TMPDIR=str(self.home),
                PATH=f'{self.home}:{os.environ["PATH"]}',
                LOG=str(self.log),
                FAIL=fail,
            ),
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.calls = self.log.read_text()
        return result

    def test_profile_cannot_override_preview_or_types(self):
        plan = self.invoke(
            '-n', '-t', 'packages', settings='DRY_RUN=0\nTYPES_ARG=sysupgrade'
        )
        self.assertEqual(plan.returncode, 0, plan.stderr)
        self.assertEqual(self.calls, '')
        self.assertIn('would back up: first packages', plan.stdout)
        self.assertNotIn('sysupgrade', plan.stdout)
        self.assertFalse(self.backups.exists())

    def test_last_host_failure_keeps_previous_backups(self):
        old = self.backups / 'first/first-packages-20250101-000000.txt'
        old.parent.mkdir(parents=True)
        old.write_text('original')
        for step in ('ssh', 'manifest', 'profiles'):
            with self.subTest(step=step):
                result = self.invoke(fail=f'second/{step}')
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('second', result.stderr)
                self.assertIn('probe second', self.calls)
                self.assertNotIn('backup ', self.calls)
                self.assertNotIn('wget', self.calls)
                self.assertEqual(
                    self.calls.count('curl '),
                    {'ssh': 0, 'manifest': 3, 'profiles': 4}[step],
                )
                self.assertEqual(set(self.backups.rglob('*')), {old.parent, old})
                self.assertEqual(old.read_text(), 'original')

    def test_failed_transfer_discards_the_whole_run_before_rotation(self):
        previous = {}
        for host in ('first', 'second'):
            (self.backups / host).mkdir(parents=True)
            for kind in ('packages', 'user-packages'):
                path = self.backups / host / f'{host}-{kind}-20250101-000000.txt'
                path.write_text(f'old {host} {kind}')
                previous[path] = path.read_bytes()
        for failure in ('disconnect', 'empty', 'last-type', 'interrupt'):
            with self.subTest(failure=failure):
                result = self.invoke(fail=failure)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('backup first', self.calls)
                self.assertIn('backup second', self.calls)
                if failure == 'last-type':
                    self.assertEqual(self.calls.count('backup '), 4)
                self.assertNotIn('OK:', result.stdout)
                self.assertEqual(
                    set(self.backups.rglob('*')),
                    set(previous) | {p.parent for p in previous},
                )
                for path, contents in previous.items():
                    self.assertEqual(path.read_bytes(), contents)

    def test_interrupted_raw_dump_cleans_partition_files(self):
        scratch = self.home / 'scratch'
        scratch.mkdir()
        for kind in ('nor', 'nand', 'emmc'):
            with self.subTest(kind=kind):
                result = self.invoke(
                    '-t',
                    kind,
                    'first',
                    fail='raw',
                    settings='export TMPDIR="$HOME/scratch"',
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('/dev/', self.calls)
                self.assertFalse(list(scratch.iterdir()))
                self.assertFalse(list(self.backups.rglob('*')))

    def run_emmc(self, failure):
        (self.home / 'truncated.gz').write_bytes(gzip.compress(b'incomplete')[:-8])
        scratch = self.home / 'scratch'
        scratch.mkdir()
        result = self.invoke(
            '-t',
            'emmc',
            'first',
            fail=failure,
            settings='export TMPDIR="$HOME/scratch"\nsleep() { :; }',
        )
        self.assertEqual(self.calls.count('dd if=/dev/mmcblk0 bs=1024'), 1)
        self.assertEqual(self.calls.count('dd if=/dev/mmcblk0p1 '), 2)
        self.assertFalse(list(scratch.iterdir()))
        return result

    def test_truncated_emmc_partition_retried_and_replaced(self):
        result = self.run_emmc('emmc-retry')
        self.assertEqual(result.returncode, 0, result.stderr)
        (backup,) = (self.backups / 'first').glob('first-emmc-*.tar')
        with tarfile.open(backup) as archive:
            parts = {
                Path(entry.name).name: gzip.decompress(
                    archive.extractfile(entry).read()
                )
                for entry in archive
                if entry.name.endswith('.bin.gz')
            }
        self.assertEqual(
            parts,
            {'mmcblk0-table.bin.gz': b'table', 'mmcblk0p1-boot.bin.gz': b'partition'},
        )

    def test_two_truncated_emmc_transfers_skip_publication_and_rotation(self):
        # Two old files with KEEP=1 make an accidental rotation observable.
        backups = self.backups / 'first'
        backups.mkdir(parents=True)
        previous = {backups / f'first-emmc-2025010{n}-000000.tar' for n in (1, 2)}
        for path in previous:
            path.write_bytes(b'previous')
        result = self.run_emmc('emmc-fail')
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('dump of mmcblk0p1 failed', result.stderr)
        self.assertEqual(set(self.backups.rglob('*')), previous | {backups})
        for path in previous:
            self.assertEqual(path.read_bytes(), b'previous')

    def test_destination_directory_cannot_be_mistaken_for_a_backup(self):
        conflict = self.backups / 'second/second-packages-20261222-000000.txt'
        conflict.mkdir(parents=True)
        clock = 'date() { echo 20261222-000000; }'
        result = self.invoke('-t', 'packages', settings=clock)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('destination is a directory', result.stderr)
        self.assertEqual(set(self.backups.rglob('*')), {conflict.parent, conflict})
        result = self.invoke(
            '-t', 'packages', 'second', settings='date() { echo 20261221-000000; }'
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(conflict.is_dir())
        self.assertTrue(
            (conflict.parent / 'second-packages-20261221-000000.txt').is_file()
        )

    def test_conflict_created_during_transfer_stops_before_publication(self):
        result = self.invoke(
            '-t',
            'packages',
            fail='conflict',
            settings='date() { echo 20261222-000000; }',
        )
        self.assertIn('backup second', self.calls)
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn('OK:', result.stdout)
        self.assertFalse(any(p.is_file() for p in self.backups.rglob('*')))

    def test_publication_failure_skips_rotation(self):
        old = self.backups / 'first/first-packages-20250101-000000.txt'
        old.parent.mkdir(parents=True)
        old.write_text('previous')
        fail_move = (
            'mv() { case "$2" in */second/*) return 7 ;; *) command mv "$@" ;; esac; }'
        )
        result = self.invoke('-t', 'packages', settings=fail_move)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn('OK: first packages', result.stdout)
        self.assertNotIn('done:', result.stdout)
        self.assertEqual(old.read_text(), 'previous')
        self.assertFalse(list(self.backups.glob('.backup.*')))

    def test_success_publishes_all_files_and_rotates_each_type(self):
        backups = self.home / 'backup folder'
        for host in ('first', 'second'):
            (backups / host).mkdir(parents=True)
            for kind in ('packages', 'user-packages'):
                (backups / host / f'{host}-{kind}-20250101-000000.txt').write_text(
                    'old'
                )
        result = self.invoke(settings='BACKUP_DIR="$HOME/backup folder"')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('done: 4 ok', result.stdout)
        files = [p for p in backups.rglob('*') if p.is_file()]
        self.assertEqual(len(files), 4)
        self.assertEqual(len({p.stat().st_mtime for p in files}), 1)
        for path in files:
            self.assertEqual(path.read_text(), f'installed-{path.parent.name}\n')

    def test_rotation_and_preview_skip_manual_copies_and_symlinks(self):
        directory = self.backups / 'first'
        directory.mkdir(parents=True)
        old = directory / 'first-packages-20250101-000000.txt'
        old.write_text('old')
        extra = {
            directory / f'first-packages-{suffix}.txt'
            for suffix in (
                'manual',
                '20250101-000000-copy',
                '20250101-12345',
                '20250101-12345x',
                '20250-01-123456',
            )
        }
        for path in extra:
            path.write_text('manual')
        link = directory / 'first-packages-20261231-000000.txt'
        link.symlink_to('first-packages-manual.txt')
        current = directory / 'first-packages-20261222-000000.txt'
        current.write_text('same second')
        clock = 'date() { echo 20261222-000000; }'
        preview = self.invoke('-n', '-t', 'packages', 'first', settings=clock)
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertEqual(preview.stdout.splitlines()[1:], [f'would prune: {old}'])
        self.assertEqual(old.read_text(), 'old')
        run = self.invoke('-t', 'packages', 'first', settings=clock)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(set(directory.iterdir()), extra | {current, link})
        self.assertTrue(link.is_symlink())
        self.assertEqual(current.read_text(), 'installed-first\n')
        for path in extra:
            self.assertEqual(path.read_text(), 'manual')

    def package_fixture(self, manager):
        # Run the actual remote shell body with synthetic database paths.
        # No external package manager or SSH client is invoked.
        (self.home / 'ssh').write_text('#!/bin/sh\nset -eu\n' + PACKAGE_SSH)
        remote = self.home / 'remote'
        remote.mkdir(exist_ok=True)
        (remote / 'opkg').unlink(missing_ok=True)
        (self.home / 'base64').unlink(missing_ok=True)
        (self.home / 'scratch').mkdir(exist_ok=True)
        (self.home / 'base').write_text('busybox - 1\nshared - 1\n')
        tools = {
            'apk': """
[ "$1 $2" = "info --rdepends" ] || exit 2
[ "$FAIL" != rdeps ] || exit 9
echo "$3 is required by:"
if [ "$3" = helper ]; then echo extra; fi
""",
            'sort': """
if [ "$FAIL" = sort ]; then echo partial; exit 3; fi
PATH=${PATH#*:} exec sort "$@"
""",
            'awk': """
if [ "$FAIL" = awk ]; then echo partial; exit 4; fi
PATH=${PATH#*:} exec awk "$@"
""",
        }
        if manager == 'opkg':
            tools['opkg'] = 'exit 1'
        for name, body in tools.items():
            path = remote / name
            path.write_text('#!/bin/sh\nset -eu\n' + body)
            path.chmod(0o700)

        def db(names):
            if manager == 'apk':
                return ''.join(f'P:{name}\n' for name in names)
            return ''.join(
                f'Package: {name}\n'
                + ('Depends: helper (>= 1)\n' if name == 'extra' else '')
                + (
                    'Installed-Time: 101\n'
                    if name in ('helper', 'extra')
                    else 'Installed-Time: 100\n'
                )
                for name in names
            )

        (self.home / 'rom').write_text(db(['shared', 'busybox', 'removed', 'baked']))
        (self.home / 'live').write_text(
            db(['helper', 'shared', 'busybox', 'extra', 'baked'])
        )

    def test_real_package_filters_and_valid_empty_result(self):
        for manager in ('apk', 'opkg'):
            self.package_fixture(manager)
            cases = {
                '-m rom': 'extra\nhelper\n',
                '-m rom -f top': 'extra\n',
                '-m rom-manifest -b base': 'baked\nremoved\n',
                '-m rom-manifest -b base -i': 'baked\n',
                '-m rom-manifest -b base -f top': 'baked\nremoved\n',
                '-m time+rom-manifest -b base': 'baked\nextra\nhelper\nremoved\n',
                '-m time+rom-manifest -b base -i -f top': 'baked\nextra\n',
            }
            if manager == 'opkg':
                cases['-m time -f top'] = 'extra\n'
            for options, expected in cases.items():
                with self.subTest(manager=manager, options=options):
                    run = self.invoke('-t', 'user-packages', 'first', options=options)
                    self.assertEqual(run.returncode, 0, run.stderr)
                    (output,) = (self.backups / 'first').glob('*.txt')
                    self.assertEqual(output.read_text(), expected)
                    self.assertFalse(list((self.home / 'scratch').iterdir()))
            (self.home / 'live').write_bytes((self.home / 'rom').read_bytes())
            run = self.invoke('-t', 'user-packages', 'first', options='-m rom')
            self.assertEqual(run.returncode, 0, run.stderr)
            (output,) = (self.backups / 'first').glob('*.txt')
            self.assertEqual(output.read_bytes(), b'')

    def test_package_failures_do_not_publish_or_rotate(self):
        old = self.backups / 'first/first-user-packages-20250101-000000.txt'
        old.parent.mkdir(parents=True)
        old.write_text('previous')
        for manager, failure, options in (
            ('apk', 'missing', '-m rom'),
            ('apk', 'empty', '-m rom-manifest -b base -i'),
            ('apk', 'rdeps', '-m rom -f top'),
            ('apk', 'awk', '-m rom'),
            ('opkg', 'sort', '-m rom'),
            ('opkg', 'sort', '-m time+rom-manifest -b base'),
            ('opkg', 'encode', '-m rom-manifest -b base'),
        ):
            with self.subTest(manager=manager, failure=failure, options=options):
                self.package_fixture(manager)
                if failure == 'missing':
                    (self.home / 'live').unlink()
                elif failure == 'empty':
                    (self.home / 'live').write_text('')
                elif failure == 'encode':
                    encoder = self.home / 'base64'
                    encoder.write_text('#!/bin/sh\necho YmFzZQo=\nexit 1\n')
                    encoder.chmod(0o700)
                run = self.invoke(
                    '-t', 'user-packages', 'first', options=options, fail=failure
                )
                self.assertNotEqual(run.returncode, 0)
                self.assertEqual(old.read_text(), 'previous')
                self.assertEqual(set(self.backups.rglob('*')), {old.parent, old})
                self.assertFalse(list((self.home / 'scratch').iterdir()))

    def test_invalid_download_stops_before_backup(self):
        old = self.backups / 'first/first-user-packages-20250101-000000.txt'
        old.parent.mkdir(parents=True)
        old.write_text('previous')
        for problem in (
            'empty-manifest',
            'empty-profiles',
            'bad-json',
            'html',
            'mixed',
            'bad-devices',
            'bad-packages',
        ):
            with self.subTest(problem=problem):
                result = self.invoke(fail=problem)
                self.assertNotEqual(result.returncode, 0)
                self.assertNotIn('backup ', self.calls)
                self.assertEqual(old.read_text(), 'previous')
                self.assertEqual(list(old.parent.iterdir()), [old])

    def test_custom_board_without_matching_profile_uses_manifest(self):
        for case in ('custom-board', 'custom-other', 'no-packages'):
            with self.subTest(case=case):
                result = self.invoke('first', fail=case)
                self.assertEqual(result.returncode, 0, result.stderr)
                encoded = re.search(r'BASELINE_B64=(\S+)', self.calls)
                self.assertIsNotNone(encoded)
                self.assertEqual(
                    set(base64.b64decode(encoded[1]).splitlines()),
                    {b'base-first', b'drop'},
                )

    def test_preparation_flag_cannot_replace_user_packages(self):
        old = self.backups / 'first/first-user-packages-20250101-000000.txt'
        old.parent.mkdir(parents=True)
        old.write_text('previous')
        for opts in ('-p -m rom', '-m rom -vip', '-vpmrom', '-m rom -b packages -p'):
            with self.subTest(opts=opts):
                run = self.invoke(options=opts)
                self.assertNotEqual(run.returncode, 0)
                self.assertIn('USER_PACKAGES_OPTS', run.stderr)
                self.assertEqual(self.calls, '')
                self.assertEqual(old.read_text(), 'previous')
        (self.home / 'packages').write_text('custom-package\n')
        run = self.invoke(options='-vmrom -bpackages')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn('backup first', self.calls)

    def test_collisions_stop_before_ssh_even_with_host_overrides(self):
        for args in ([], ['-n'], ['first', 'two@first'], ['first', 'first']):
            with self.subTest(args=args):
                run = self.invoke(*args, settings='HOSTS="one@first two@first"')
                self.assertNotEqual(run.returncode, 0)
                self.assertIn('duplicate backup destination', run.stderr)
                self.assertEqual(self.calls, '')
                self.assertFalse(self.backups.exists())
        run = self.invoke('-n', 'one@first', settings='HOSTS="one@first two@first"')
        self.assertEqual(run.returncode, 0, run.stderr)

    def test_deadline_for_each_ssh_command(self):
        timer = self.home / 'timeout'
        timer.write_text(
            '#!/bin/sh\nset -eu\n'
            'echo "$1 $2 $3 $4" >> "$HOME/timers"\nshift 3\nexec "$@"\n'
        )
        timer.chmod(0o700)
        log = self.home / 'timers'
        for setting, seconds in (('', 3600), ('SSH_COMMAND_TIMEOUT=91', 91)):
            log.write_text('')
            run = self.invoke('first', settings=setting)
            self.assertEqual(run.returncode, 0, run.stderr)
            # SSH probe, package baseline, packages and filtered packages.
            self.assertEqual(
                log.read_text().splitlines(),
                [f'--foreground --kill-after=5 {seconds} ssh'] * 4,
            )

    def test_missing_timer_stops_before_ssh_and_gtimeout_works(self):
        for name in ('date', 'mkdir', 'mktemp', 'mv', 'rm', 'touch', 'tr', 'wc'):
            (self.home / name).symlink_to(shutil.which(name))
        args = ('-t', 'packages', 'first')
        preview = self.invoke('-n', *args, settings='PATH="$HOME"')
        self.assertEqual(preview.returncode, 0, preview.stderr)
        run = self.invoke(*args, settings='PATH="$HOME"')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('GNU timeout', run.stderr)
        self.assertEqual(self.calls, '')
        self.assertFalse(self.backups.exists())

        timer = self.home / 'gtimeout'
        timer.write_text('#!/bin/sh\necho timer >> "$LOG"\nshift 3\nexec "$@"\n')
        timer.chmod(0o700)
        run = self.invoke(*args, settings='PATH="$HOME"')
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.calls.count('timer\n'), 2)

    def test_timed_ssh_can_read_from_controlling_terminal(self):
        # SSH receives the remote script on stdin but reads prompts from /dev/tty.
        (self.home / 'ssh').write_text(
            '#!/bin/sh\nset -eu\nIFS= read -r answer </dev/tty\necho "$answer"\n'
        )

        def attach_terminal():
            os.setsid()
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)

        master, slave = os.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        # No process drains the terminal's echo. Darwin waits for pending
        # output when the session leader exits, which can deadlock wait().
        tty.setraw(slave)
        os.write(master, b'synthetic-reply\n')
        run = subprocess.run(
            [ROOT / 'list-user-packages.sh', '-m', 'rom', 'first'],
            cwd=self.home,
            env=dict(
                HOME=str(self.home),
                TMPDIR=str(self.home),
                PATH=f'{self.home}:{os.environ["PATH"]}',
                SSH_COMMAND_TIMEOUT='1',
            ),
            stdin=slave,
            preexec_fn=attach_terminal,
            text=True,
            capture_output=True,
            timeout=10,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(run.stdout, 'synthetic-reply\n')

    def test_hanging_ssh_is_killed_before_publication(self):
        old = self.backups / 'first/first-user-packages-20250101-000000.txt'
        old.parent.mkdir(parents=True)
        old.write_text('previous')
        # Real GNU timeout, fake SSH. Only the last package query hangs.
        run = self.invoke(fail='hang', settings='SSH_COMMAND_TIMEOUT=1')
        self.assertNotEqual(run.returncode, 0)
        self.assertIn('SSH command timed out after 1s', run.stderr)
        self.assertEqual(self.calls.count('backup '), 4)
        self.assertNotIn('OK:', run.stdout)
        self.assertEqual(set(self.backups.rglob('*')), {old.parent, old})
        self.assertEqual(old.read_text(), 'previous')

    def test_raw_timeouts_stop_even_optional_probes_and_retries(self):
        scratch = self.home / 'scratch'
        scratch.mkdir()
        for kind, step, expected in (
            ('nor', 'dump', ['dump']),
            ('nand', 'dump', ['dump']),
            ('emmc', 'names', ['names']),
            ('emmc', 'probe', ['names', 'probe']),
            ('emmc', 'dump', ['names', 'probe', 'dump']),
        ):
            for status in (124, 137):
                with self.subTest(kind=kind, step=step, status=status):
                    run = self.invoke(
                        '-t',
                        kind,
                        'first',
                        fail=f'deadline-{step}-{status}',
                        settings='export TMPDIR="$HOME/scratch"\nsleep() { :; }',
                    )
                    self.assertEqual(run.returncode, status, run.stderr)
                    self.assertIn('SSH command timed out', run.stderr)
                    self.assertEqual(
                        re.findall(r'^step (\w+)', self.calls, re.M), expected
                    )
                    self.assertFalse(list(scratch.iterdir()))
                    self.assertFalse(list(self.backups.rglob('*')))

    def test_normal_mtd_failure_still_retries(self):
        run = self.invoke(
            '-t', 'nor', 'first', fail='mtd-retry', settings='sleep() { :; }'
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertEqual(self.calls.count('step dump'), 2)

    def test_prepare_once_per_host_before_any_backup(self):
        result = self.invoke()
        self.assertEqual(result.returncode, 0, result.stderr)
        before, after = self.calls.split('backup ', 1)
        self.assertEqual(before.count('probe '), 2)
        self.assertEqual(self.calls.count('ConnectTimeout=5'), 8)
        self.assertEqual(self.calls.count('ServerAliveInterval=15'), 8)
        self.assertEqual(self.calls.count('ServerAliveCountMax=3'), 8)
        self.assertEqual(before.count('--connect-timeout 5'), 4)
        self.assertEqual(before.count('--max-time 30'), 4)
        self.assertNotIn('curl ', after)
        for host in ('first', 'second'):
            self.assertIn(f'metadata {host}', before)
            files = list((self.backups / host).glob('*.txt'))
            self.assertEqual(len(files), 2)
            for path in files:
                self.assertEqual(path.read_text(), f'installed-{host}\n')
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        encoded = re.findall(r'backup (\w+) .*BASELINE_B64=(\S+)', self.calls)
        self.assertEqual(len(encoded), 2)
        for host, data in encoded:
            self.assertEqual(
                set(base64.b64decode(data).splitlines()),
                {f'base-{host}'.encode(), b'extra'},
            )

    def test_configured_timeouts_and_selected_host(self):
        result = self.invoke(
            'first',
            settings=(
                'CONNECT_TIMEOUT=2\nDOWNLOAD_TIMEOUT=7\n'
                'SSH_OPTS="-o ConnectTimeout=60 -o ServerAliveInterval=45 '
                '-o ServerAliveCountMax=8"'
            ),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = [
            line
            for line in self.calls.splitlines()
            if line.startswith(('probe ', 'metadata ', 'backup '))
        ]
        self.assertEqual(len(calls), 4)
        for line in calls:
            self.assertLess(
                line.index('ConnectTimeout=2'), line.index('ConnectTimeout=60')
            )
            self.assertLess(
                line.index('ServerAliveInterval=45'),
                line.index('ServerAliveInterval=15'),
            )
            self.assertLess(
                line.index('ServerAliveCountMax=8'), line.index('ServerAliveCountMax=3')
            )
        self.assertEqual(self.calls.count('--connect-timeout 2'), 2)
        self.assertEqual(self.calls.count('--max-time 7'), 2)
        self.assertNotIn('second', self.calls)

    def test_no_download_needed(self):
        (self.home / 'base').write_text('custom - 1\n')
        for args, options in [
            (['-t', 'packages'], '-m rom-manifest'),
            ([], '-m rom'),
            ([], '-m rom-manifest -b base'),
        ]:
            with self.subTest(args=args, options=options):
                result = self.invoke(*args, options=options)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertNotIn('curl ', self.calls)
                self.assertNotIn('metadata ', self.calls)

    def test_dry_run_and_bad_settings_do_no_io(self):
        result = self.invoke('-n')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.calls, '')
        for setting in (
            'SSH_COMMAND_TIMEOUT=0',
            'SSH_COMMAND_TIMEOUT=-1',
            'SSH_COMMAND_TIMEOUT=abc',
            'CONNECT_TIMEOUT=0',
            'DOWNLOAD_TIMEOUT=-1',
            'DOWNLOAD_TIMEOUT=abc',
        ):
            with self.subTest(setting=setting):
                result = self.invoke(settings=setting)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(self.calls, '')
        self.assertFalse(self.backups.exists())
