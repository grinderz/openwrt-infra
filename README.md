# openwrt-infra

Manage OpenWrt routers from a workstation. Chezmoi prepares the local
client configuration. Pyinfra installs selected files and adblock rules
over SSH. The standalone shell scripts also work without pyinfra or
chezmoi. NAND backups need `nand-utils` on the device.

## Configuration

Use Python 3.11+, GNU Make, chezmoi and pyinfra 3.10+ on the workstation.
On Arch Linux install pyinfra from the AUR with `yay -S pyinfra`. If
`pyinfra --version` fails to import `cyclopts` with AUR package 3.11.3-1,
install `python-cyclopts` from extra. On macOS use `uv tool install pyinfra`
and GNU Make (`gmake`).

Local profiles and router deployments use the same inventory at
`$XDG_CONFIG_HOME/openwrt-infra/source/chezmoi.toml`. An unset or empty
`XDG_CONFIG_HOME` defaults to `~/.config`. Keep the private directory
outside the Git checkout and share it only with trusted administration
devices. Link `source` to that directory, or create it and copy
[chezmoi.example.toml](chezmoi.example.toml) to `source/chezmoi.toml`
for a new inventory.

```text
~/.config/openwrt-infra/source/
├── chezmoi.toml
└── hosts/<ssh-alias>/etc/...
```

Set `OPENWRT_CONFIG` to use a different TOML file. Deployments look for
private router files in `hosts/` beside the selected inventory.
The configuration contains trusted shell commands for retrieving passwords.
Keep passwords in the password manager. Keep VPN sessions, backups and
signing keys outside this tree.

Run `make help` to list the targets. Four commands manage the local
profiles. Each validates the inventory and renders the templates privately
before running its own checks or applying changes.

```sh
make config.check    # validate the inventory, retention, timeouts and rendering
make config.status   # filenames only
make config.apply    # explicitly apply the local configuration
make config.verify   # fail if installed profiles differ or inactive ones remain
```

**Use `make config.status` to preview changes.** The four targets ignore
`args` and `ARGS`. Passing `args=--dry-run` to `make config.apply` still
applies the profiles. For a [router deployment](#router-deployments),
`args=--dry` goes to pyinfra and opens an SSH connection.

The repository's `chezmoi/` templates render into the local
`~/.config/openwrt-infra/scripts/` directory, alongside `source/`.
Chezmoi keeps its own state in `~/.local/state/openwrt-infra/chezmoi.boltdb`.
All clients honor `XDG_CONFIG_HOME`. Set `XDG_STATE_HOME` to relocate the state
directory. A router deployment never runs chezmoi apply.

| File under `~/.config/openwrt-infra/scripts/` | Input |
| --- | --- |
| `backup-openwrt.conf` | `[data.backup]` and all routers with `backup = true` |
| `update-openvpn-password.conf` | `[data.hosts.openvpn]` on a single router |

To generate the backup profile, set `backup = true` on at least one
`[[data.hosts]]` entry and supply all five keys in `[data.backup]`.
The [example](chezmoi.example.toml) also shows optional timeouts.

| Required key | Shell variable | Meaning |
| --- | --- | --- |
| `dir` | `BACKUP_DIR` | Destination directory |
| `types` | `TYPES` | Space-separated backup types |
| `keep` | `KEEP` | Copies per host and type. Use a nonnegative integer. Zero keeps all copies. |
| `ssh_opts` | `SSH_OPTS` | Extra SSH options. Use `""` for none. |
| `user_packages_opts` | `USER_PACKAGES_OPTS` | Options for `list-user-packages.sh`, for example `"-m rom"`. |

### Switching existing clients

Keep a private copy of the previous TOML, its `hosts/` directory and the
installed profiles until `make config.verify` succeeds.

If your inventory is in `~/sync/openwrt/infra/`, apply the OpenWrt links
from dotfiles first. Check that `~/.config/openwrt-infra/source` points
to that directory. The existing `scripts/` directory stays local.
To use the inventory before setting up the link,
set `OPENWRT_CONFIG="$HOME/sync/openwrt/infra/chezmoi.toml"` for the
Make invocation.

**For a legacy TOML, migrate all fields in one edit.**
Rename `data.openwrt_hosts` to `data.hosts`
including nested tables, and `[data.openwrt_scripts]` to `[data.backup]`.
In that table rename `backup_dir`, `backup_types` and `backup_keep` to
`dir`, `types` and `keep`. With only the host entries migrated,
`make config.check` can succeed while the backup profile is skipped.

Run `make config.check`. On a fresh workstation that should run backups,
confirm that `make config.status` lists `scripts/backup-openwrt.conf`
before applying.

Check the profiles you use with the same `-c FILE` override as any scheduled
jobs.

- Run `./backup-openwrt.sh -n` to check SSH aliases and backup destinations
  offline.
- Run `./update-openvpn-password.sh -n -p dummy` to check the selected
  interface. This contacts the router over SSH. The placeholder skips
  the password lookup. Never pass a real password on the command line.

To roll back, restore the previous revision, private directory and
profiles and recheck the destinations.

When you remove an optional section, chezmoi stops managing its files.
The scripts can still read them. The configuration targets report any
remaining profiles by path, including broken symlinks. `config.verify`
fails until you review these files and move obsolete ones out of the
scripts directory. `config.apply` still updates active profiles and
leaves inactive files untouched.

## Router deployments

Each `[[data.hosts]]` entry supplies one SSH alias (`ssh`, falling
back to `name`). For `user@router`, use the full value in the Make
target and private directory. Pyinfra passes the username and hostname
separately to SSH. Pick one exact alias per invocation. Public uploads
to Dropbear use SCP.

For SSH security keys such as a YubiKey, Make checks the chosen alias
with `ssh -G`. If it has one `IdentityFile` and the adjacent `.pub` file
identifies an Ed25519-SK or ECDSA-SK key, Make loads that identity into a
temporary OpenSSH agent for this run. This follows the machine-specific
key in the SSH config rendered by dotfiles. Touch the key when it blinks,
including on dry runs. Other keys and aliases with multiple identities
use pyinfra's normal authentication.

Set `PYINFRA_SSH_KEY` to an absolute key path to choose the identity
explicitly. Pass `PYINFRA_SSH_KEY=` to skip discovery and keep using
the current agent. Both overrides work in the environment or on the
Make command line.

```sh
make infra.openwrt.router-example deploy=openwrt-files args=--dry
make infra.openwrt.router-example deploy=openwrt-adblock args=--dry
```

A dry run contacts the device to read facts. Omit `args=--dry` to
apply after reviewing the plan. Avoid `--diff` for private files.
The `openwrt-adblock` deployment installs `coreutils-sha1sum` via apk or
opkg on devices without `sha1sum` so later uploads can skip identical files.
The `openwrt-files` deployment does not install packages.

The `deploy` string contains space-separated entries of the form
`<pattern>[:mode[:user[:group]]][@boot][@keep]` under `infra/files/openwrt/`.
Each path mirrors the router root. For example, `usr/bin/modem-reset.sh`
installs as `/usr/bin/modem-reset.sh`. Keep public files in subdirectories.
If a `deploy` pattern selects a file directly under `infra/files/openwrt/`,
the planner rejects the entire plan.

When updating an existing TOML, prefix bare script names and patterns
with `usr/bin/` in each router's `deploy` string. Preserve the order, mode,
owner and flags. For example, `patch-*.sh@boot@keep` becomes
`usr/bin/patch-*.sh@boot@keep`. The installed paths stay the same.
Use the pyinfra dry run above to check each router's plan.
`make config.check` checks the local profiles without expanding deploy globs.

`@boot` registers a startup command in `/etc/rc.local` and `@keep` adds the path
to `/etc/sysupgrade.conf`. Changes under `/etc/sysctl.d/` reload sysctl.

On rtr3, deploy `usr/bin/patch-fw4-offload.sh@boot@keep` together with
`etc/nftables.d/11-fixttl-rtr3.nft@keep`. Flowtable hits skip the IPv4
TTL 64 rules in prerouting and postrouting. When this file is present,
the patch prevents TCP and UDP flows entering or leaving `wwan0` from
joining the flowtable. Other interfaces retain the threshold of 30
original-direction packets.

To apply the patch before the next boot, run `/usr/bin/patch-fw4-offload.sh`
on the router. A changed template triggers `fw4 check` and `fw4 reload`.
Verify both interface exclusions on the `flow add @ft` rule with
`nft list chain inet fw4 forward`. The flowtable device list can still
include `wwan0`.

Files under `hosts/<ssh-alias>/` mirror the device root with `@keep` and
mode 0600 or 0700 for executables. Check that the intended service can
read each private file. Pyinfra streams private data through SSH stdin.
The remote shell uses `base64 -d` to preserve arbitrary bytes, checks the
byte count and sets ownership and mode in a 0700 temporary directory next
to the destination. It renames the file only after these steps succeed.
It removes its own temporary data on failure, including early EOF.
After a power loss or SIGKILL, inspect any remaining `.openwrt-upload-*`
directories once all deployments have stopped. Symlinks and Syncthing
metadata are skipped. Each `@keep` entry must occupy its own line.
A comment or an entry for a different file such as `config.old` does
not count.
Unmatched patterns abort the plan. Before scheduling uploads, the planner
reports conflicting router paths if two files share a destination or one
file would have to be a directory for another.

The adblock deployment uses the host's `adblock.allow` list. It skips hosts
without an adblock table and reloads the service only on changes. Run
`make openwrt.adblock-feeds` after an adblock upgrade to rebuild the complete
feed file from upstream and `infra/scripts/adblock.extra.feeds`. Override
`ADBLOCK_BRANCH` when needed. Review the generated file before deploying.

If `blocked_domains` drops to zero after an upgrade, check the feed rules
first. The custom list replaces the defaults. Adblock can silently skip
feeds whose rules it cannot parse. Run `make test` to check the generator
and the shipped overlay. A changed feed file also clears the cached lists
before reload so the router parses them with the new rules.

Keep the stricter separator for Adblock Plus lists in the overlay. A rule
such as `||example.org^*/banner.js$third-party` targets a path. Splitting
at the first caret would turn it into a DNS block for all of `example.org`.

## Workstation scripts

Common conventions

- Scripts use shell `KEY=VALUE` files. Each script includes a commented
  `*.conf.example`. The default path is
  `~/.config/openwrt-infra/scripts/<script>.conf`. Use `-c` to select
  another file. Chezmoi renders these files from the router inventory.
- Hosts are anything ssh accepts, including `~/.ssh/config` aliases and
  `user@host`.
- `-v` on any script prints verbose diagnostics to stderr.
- `-n` on any workstation script that changes something (`backup-openwrt.sh`,
  `update-openvpn-password.sh`, `unpack-firmware.sh`) is a dry run: it
  prints what would be done and changes nothing.
- `lib.sh` holds shared helpers (`vlog`, `die`, config loading) — it is
  sourced by the other scripts, not run directly.

### backup-openwrt.sh

Before writing or rotating any backups, the script checks SSH access to
every selected host. For `user-packages` it also prepares any required
package lists. If any check or download fails, the entire run stops and
existing backups stay untouched. A dry run (`-n`) skips all network access.

The workstation downloads each required manifest and device profile once
per host using `curl` and reads `profiles.json` with `jq`. A failed download
ends the run immediately. Package lists are kept only for this run.

Set optional timeouts in `[data.backup]` in the selected inventory.
Use positive whole seconds.

| TOML key | Shell setting | Default | Scope |
|---|---|---|---|
| `connect_timeout` | `CONNECT_TIMEOUT` | 5 | SSH and HTTP connection setup. Takes precedence over `ConnectTimeout` in `SSH_OPTS`. |
| `download_timeout` | `DOWNLOAD_TIMEOUT` | 30 | Each HTTP file, including connection setup. |
| `ssh_command_timeout` | `SSH_COMMAND_TIMEOUT` | 3600 | Each SSH command, including an individual partition dump. |

Both backup and package commands need GNU `timeout` on the workstation
(`gtimeout` also works with Homebrew coreutils). The command deadline
includes connection setup. Each partition has its own budget. Increase
`ssh_command_timeout` for slow flash or large eMMC partitions. A timeout
aborts the run without publishing or rotating backups. It stops the local
SSH client. A remote command may continue until it notices the disconnect.

Both backup and package commands use OpenSSH keepalives to detect a lost
connection after login. The defaults are `ServerAliveInterval=15` and
`ServerAliveCountMax=3`. Override them in `SSH_OPTS` or pass `-o` options
after the host when running `list-user-packages.sh` directly. The command deadline also covers
an SSH server that still answers keepalives while a command stalls.
The entire backup can take longer than one command deadline.

The script stages all selected hosts and backup types in a private
temporary directory under `BACKUP_DIR`. Budget space for one complete run
alongside the previous backups. If any transfer or verification fails, the
script discards the staged files without publishing or rotating anything.

After every file passes verification, the script moves the files into
place and then rotates older copies (`KEEP`). Publication is per file.
An interruption during publication can leave part of the new set in place.
Rotation starts only after all moves succeed. Only regular files with the
expected host, type, `YYYYMMDD-HHMMSS` timestamp and extension count toward
`KEEP`. Rotation skips symbolic links and differently named manual copies.

Backup types (per host, extensible — see the script header):

| Type | Contents |
|---|---|
| `sysupgrade` | standard config backup (`sysupgrade -b`), restorable via `sysupgrade -r` or LuCI |
| `packages` | list of installed packages (opkg or apk) |
| `user-packages` | packages installed by the user (via `list-user-packages.sh`) |
| `overlay` | full copy of the writable overlay (`/overlay/upper`) |
| `nor` | raw dump of all mtd partitions (NOR flash); off by default |
| `nand` | same for NAND, needs `nand-utils` on the device; off by default |
| `emmc` | raw dump of all eMMC partitions, gzipped on the device; off by default |

The raw dump types are off by default because the images contain secrets
(keys, passwords) and radio calibration data.

```sh
cp backup-openwrt.conf.example backup-openwrt.conf   # edit HOSTS, BACKUP_DIR, TYPES
./backup-openwrt.sh -n -c backup-openwrt.conf        # dry run: what would be written/pruned
./backup-openwrt.sh -c backup-openwrt.conf           # back up everything
./backup-openwrt.sh -c backup-openwrt.conf router-a  # only this host
./backup-openwrt.sh -v -t "sysupgrade emmc" -c backup-openwrt.conf router-a
```

Backups land in `BACKUP_DIR/<host>/<host>-<type>-<timestamp>.<ext>`.
The directory name omits the SSH user. Select each host only once per run.
For example, `one@router` and `two@router` would share a destination, so
the script rejects that selection before connecting.

### list-user-packages.sh

Lists packages installed by the user on a device, i.e. not part of the
flashed image. Works with both opkg and apk firmwares. Comparison modes
(`-m`, required):

| Mode | How it decides |
|---|---|
| `rom` | diff against the package database in `/rom` (squashfs images) |
| `time` | `Installed-Time` heuristic — packages newer than the firmware build time (opkg only) |
| `rom-manifest` | packages baked into a custom image on top of the default set (`/rom` vs the official image manifest) |
| `time+rom-manifest` | union of the two: installed after flashing plus baked into the image (apk: the `/rom` diff stands in for `time`) |

- `-f top` keeps only packages nothing else depends on.
- `-u` excludes packages in the official image manifest, including upgraded
  stock packages. The `rom` and `time` modes skip downloads by default.
- `-b file` uses an explicit local manifest for custom builds and skips downloads.
- `-p` prints only the package list used for comparison. The backup script
  runs this step before copying and reuses the result with `-b`. Leave `-p`
  out of `USER_PACKAGES_OPTS`. Downloaded manifests must contain
  `package - version` rows. If no profile matches a custom board, the
  manifest alone provides the baseline.

```sh
./list-user-packages.sh -m rom root@192.0.2.1
./list-user-packages.sh -v -m rom -f top router-a  # hand-installed only
./list-user-packages.sh -m time -u router-b         # non-squashfs image
./list-user-packages.sh -m rom-manifest -i -b custom.manifest router-c
```

Output is one package name per line — feed it to `opkg install`/`apk add`
after a clean flash to rebuild the device.

### update-openvpn-password.sh

Updates the OpenVPN password (and optionally the username) of a
luci-proto-openvpn interface on a device and restarts the interface. The
credential location is detected automatically: uci options in
`/etc/config/network`, an inline `<auth-user-pass>` block in the `.ovpn`
file, or a separate `auth-user-pass PATH` credentials file. After the
restart it waits for the interface to come up, so a wrong password is
reported instead of silently retrying.

The password travels base64-encoded over SSH stdin. The local `-p`
option and remote `uci set` expose arguments to process inspection on
their respective hosts. Use `PASSWORD_CMD`
in the config for a password manager lookup, or supply the password via
stdin with an interactive silent prompt or a pipe. The `-p` option exposes
its value on the local command line. Reserve it for dry-run placeholders.

```sh
cp update-openvpn-password.conf.example router-a-vpn.conf   # edit HOST, IFACE
./update-openvpn-password.sh -n -p dummy -c router-a-vpn.conf  # dry run over SSH
./update-openvpn-password.sh -c router-a-vpn.conf           # prompts for the password
pass show vpn/router-a | ./update-openvpn-password.sh -c router-a-vpn.conf
```

### unpack-firmware.sh

Extracts the root filesystem from a firmware image: finds the SquashFS
offset with `binwalk`, extracts the bytes with `tail -c` and unpacks them with
`unsquashfs`. Needs `binwalk` and `squashfs-tools` locally.

```sh
./unpack-firmware.sh openwrt-24.10.2-ath79-generic-tl-wdr4300-v1-squashfs-sysupgrade.bin
# -> ./<image-name>-root/ with the unpacked root fs
./unpack-firmware.sh -n image.bin      # dry run: only report the SquashFS offset and target dir
```

## Development

- `make lint` runs ShellCheck, Ruff and pre-commit.
- `make test` exercises the shell scripts, adblock generator, inventory and
  upload plan offline with temporary data. The feed and backup tests need jq.
- `make test.config` checks the generated script profiles with
  chezmoi using synthetic settings. The first-run test applies a sample
  configuration inside a temporary home directory.

CI runs these checks on pushes to main and pull requests. Renovate tracks
the pinned tools, hooks and workflow actions.
