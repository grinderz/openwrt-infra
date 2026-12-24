#!/bin/sh
# Lists packages installed by the user on a remote OpenWrt device
# (i.e. not part of the stock/flashed image).
#
# Usage:   ./list-user-packages.sh [-v] [-p] [-u] [-i] [-b file] -m mode [-f filter] [user@]host [ssh options...]
# Example: ./list-user-packages.sh -v -m rom -f top root@192.0.2.1
#
#   -v         verbose output (detection method, counters) to stderr
#   -p         print the baseline only, empty for modes that need no manifest
#   -m mode    comparison method (required):
#                rom   — diff against the package database in /rom (squashfs);
#                        fails if /rom is not available
#                time  — Installed-Time heuristic (opkg only): packages newer
#                        than the firmware build time are considered
#                        user-installed
#                rom-manifest — packages present in the /rom image but absent
#                        from the manifest: what was baked into a custom image
#                        on top of the default package set (implies -u)
#                time+rom-manifest — union of time and rom-manifest: what
#                        changed after flashing plus what was baked into the
#                        image (implies -u); apk keeps no install time, so
#                        there the diff against /rom stands in for time
#   -u         exclude packages listed in the image manifest (works in all
#              modes). In time mode this hides stock packages manually
#              updated via opkg upgrade: they have a fresh Installed-Time
#              but belong to the default package set. Packages baked into a
#              custom image but absent from the official manifest are still
#              shown. The manifest is taken from -b, otherwise downloaded
#              from downloads.openwrt.org on this machine using curl.
#              CONNECT_TIMEOUT (5) and DOWNLOAD_TIMEOUT (30) are in seconds.
#              SSH_COMMAND_TIMEOUT limits each SSH command (3600 seconds).
#              A failed download stops the run. The downloaded manifest
#              is augmented with the device profile's default packages from
#              profiles.json (device_packages of the profile whose
#              supported_devices lists the board name); if no profile
#              matches, the manifest alone is used (logged with -v)
#   -b file    local file with the manifest package list — a manifest from
#              downloads.openwrt.org or just one name per line (first field
#              is used); implies -u
#   -i         (for -m rom-manifest / time+rom-manifest) keep only packages
#              that are currently installed: baked-in packages later removed
#              by the user are dropped (other modes list installed packages
#              by definition)
#   -f filter  result filtering:
#                all   — all user-installed packages (default)
#                top   — only packages no other installed package depends on
#                        (what was installed by hand, without packages pulled
#                        in as dependencies)

set -eu

# shellcheck source=lib.sh
. "$(dirname "$0")/lib.sh"

usage() {
    echo "Usage: $0 [-v] [-p] [-u] [-i] [-b file] -m rom|time|rom-manifest|time+rom-manifest [-f all|top] [user@]host [ssh options...]" >&2
    exit 1
}

# Internal preflight for backup-openwrt.sh. Never let the baseline-only
# mode replace a real list, which may legitimately be empty.
CHECK_OPTIONS=0
if [ "${1:-}" = --check-options ]; then
    CHECK_OPTIONS=1
    shift
    for option do
        [ "$option" != -- ] || die "unexpected -- in USER_PACKAGES_OPTS"
    done
fi
VERBOSE=0
PREPARE=0
MODE=
FILTER=all
UPGRADED=0
INSTALLED_ONLY=0
BASEFILE=
while getopts "vpuim:f:b:" opt; do
    case $opt in
        v) VERBOSE=1 ;;
        p) PREPARE=1 ;;
        u) UPGRADED=1 ;;
        i) INSTALLED_ONLY=1 ;;
        b) BASEFILE=$OPTARG; UPGRADED=1 ;;
        m) MODE=$OPTARG ;;
        f) FILTER=$OPTARG ;;
        *) usage ;;
    esac
done
shift $((OPTIND - 1))

case $MODE in
    rom|time) ;;
    rom-manifest|time+rom-manifest) UPGRADED=1 ;;   # these modes are defined by the manifest diff
    "") echo "ERROR: mode is required (-m rom|time|rom-manifest|time+rom-manifest)" >&2; usage ;;
    *) echo "ERROR: unknown mode '$MODE' (expected: rom, time, rom-manifest, time+rom-manifest)" >&2; usage ;;
esac
case $FILTER in
    all|top) ;;
    *) echo "ERROR: unknown filter '$FILTER' (expected: all, top)" >&2; usage ;;
esac

if [ "$CHECK_OPTIONS" = 1 ]; then
    [ "$PREPARE" = 0 ] || die "USER_PACKAGES_OPTS cannot include -p"
    [ "$#" = 0 ] || die "unexpected arguments in USER_PACKAGES_OPTS"
    exit 0
fi

[ $# -ge 1 ] || usage
HOST=$1
shift
configure_timeouts
# Keep caller-supplied keepalives ahead of the defaults, including for -p.
set -- -o "ConnectTimeout=$CONNECT_TIMEOUT" "$@" -o ServerAliveInterval=15 -o ServerAliveCountMax=3

# A failed or partial transfer must not turn into a smaller package list.
download() {
    curl -q -fgsSL --connect-timeout "$CONNECT_TIMEOUT" --max-time "$DOWNLOAD_TIMEOUT" "$1" \
        || die "$HOST: download failed: $1"
}

BASELINE=
if [ -n "$BASEFILE" ]; then
    [ -f "$BASEFILE" ] || die "baseline file '$BASEFILE' not found"
    BASELINE=$(awk 'NF { print $1 }' "$BASEFILE")
elif [ "$UPGRADED" = 1 ]; then
    # The remote shell expands the release information.
    # shellcheck disable=SC2016
    INFO=$(run_timed_ssh -n "$@" "$HOST" '. /etc/openwrt_release || exit 1
        echo "${DISTRIB_RELEASE:-} ${DISTRIB_TARGET:-}"
        ubus call system board 2>/dev/null | jsonfilter -e "@.board_name" 2>/dev/null || true') \
        || die "$HOST: cannot read OpenWrt release"
    REL=$(printf '%s\n' "$INFO" | sed -n '1s/ .*//p')
    TGT=$(printf '%s\n' "$INFO" | sed -n '1s/^[^ ]* //p')
    BOARD=$(printf '%s\n' "$INFO" | sed -n '2p')
    [ -n "$REL" ] && [ -n "$TGT" ] || die "$HOST: missing release or target"
    TGT_DASH=$(printf '%s' "$TGT" | tr '/' '-')
    if [ "$REL" = SNAPSHOT ]; then
        URL="https://downloads.openwrt.org/snapshots/targets/$TGT/openwrt-$TGT_DASH.manifest"
    else
        URL="https://downloads.openwrt.org/releases/$REL/targets/$TGT/openwrt-$REL-$TGT_DASH.manifest"
    fi
    vlog "$HOST: downloading $URL"
    MANIFEST=$(download "$URL")
    # Official manifests use "package - version". A captive portal can
    # return an HTML page with HTTP 200. Local -b lists may omit versions.
    printf '%s\n' "$MANIFEST" | awk '
        !NF { next }
        NF != 3 || $2 != "-" || $1 !~ /^[[:alnum:]_][[:alnum:]_.+-]*$/ || $3 ~ /[<>]/ { bad=1 }
        { found=1 }
        END { exit (!found || bad) }' || die "$HOST: invalid or empty manifest"
    DEVPKGS=
    if [ -n "$BOARD" ]; then
        PROFILES=$(download "${URL%/*}/profiles.json")
        # A missing board match is valid for custom images. Empty or malformed
        # input must fail even when there are no device-specific packages.
        DEVPKGS=$(printf '%s\n' "$PROFILES" | jq -ser --arg board "$BOARD" '
            def strings_for($key):
                if has($key) then
                    .[$key] |
                    if type == "array" and all(.[]; type == "string" and length > 0)
                    then . else error("invalid " + $key) end
                else [] end;
            if length != 1 or (.[0].profiles | type) != "object"
            then error("expected a profiles object") else . end
            | first(.[0].profiles[] | select(strings_for("supported_devices") | index($board)))
            // {}
            | strings_for("device_packages")
            | if all(.[]; test("^-?[a-zA-Z0-9_][a-zA-Z0-9_.+-]*$"))
              then join("\n") else error("invalid device package") end
        ') || die "$HOST: cannot read profiles.json"
        if [ -z "$DEVPKGS" ]; then
            vlog "$HOST: no matching profile packages, using the manifest alone"
        fi
    fi
    # A leading minus in device_packages removes a default package.
    BASELINE=$(printf '%s\n%s\n' "$MANIFEST" "$DEVPKGS" | awk '
        NF == 0 { next }
        substr($1, 1, 1) == "-" { neg[substr($1, 2)]; next }
        { seen[$1] }
        END { for (p in seen) if (!(p in neg)) print p }')
fi

if [ "$UPGRADED" = 1 ] && [ -z "$BASELINE" ]; then
    die "$HOST: empty package baseline"
fi
if [ "$PREPARE" = 1 ]; then
    if [ -n "$BASELINE" ]; then printf '%s\n' "$BASELINE"; fi
    exit 0
fi

# Pass the baseline as a single shell word on the SSH command line.
BASELINE_B64=
if [ -n "$BASELINE" ]; then
    # Check the encoder separately. A failed encoder may emit a valid prefix.
    encoded=$(printf '%s\n' "$BASELINE" | base64)
    BASELINE_B64=$(printf '%s' "$encoded" | tr -d '\n')
fi

# All analysis runs on the device itself in a single ssh call.
# VERBOSE/MODE/FILTER/UPGRADED are passed to the remote shell via the command line.
# stdout is buffered locally so the package list does not interleave with
# verbose logs (stderr travels over ssh as a separate stream, order is not
# guaranteed).
# Keep the heredoc outside $(): macOS sh can mistake a remote case
# pattern for the end of the command substitution.
list_remote_packages() {
    # The option variables expand on the client on purpose.
    run_timed_ssh "$@" "$HOST" "VERBOSE=$VERBOSE MODE=$MODE FILTER=$FILTER UPGRADED=$UPGRADED INSTALLED_ONLY=$INSTALLED_ONLY BASELINE_B64=$BASELINE_B64 sh -s" <<'REMOTE'
set -eu

STATUS=/usr/lib/opkg/status
ROM_STATUS=/rom/usr/lib/opkg/status
APK_DB=/lib/apk/db/installed
ROM_APK_DB=/rom/lib/apk/db/installed

vlog() {
    if [ "${VERBOSE:-0}" = 1 ]; then
        echo "# $*" >&2
    fi
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

# Run each data-producing command separately under set -e. A failure in a
# pipeline can otherwise turn into a successful empty list on POSIX sh.
# Only this invocation can read or remove these intermediate files.
umask 077
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
trap 'exit 1' HUP INT TERM

# Bare names are common to both managers. An empty package DB is an error,
# even though comparing two valid databases can produce an empty answer.
read_names() {
    [ -f "$1" ] || die "mode '$MODE' requires $1"
    case $manager in
        apk)  awk '/^P:./ {print substr($0, 3)}' "$1" ;;
        opkg) awk '/^Package:/ && NF > 1 {print $2}' "$1" ;;
    esac > "$2"
    [ -s "$2" ] || die "no packages in $1"
}

# Image packages share busybox's Installed-Time. Keep only newer packages.
opkg_time_names() {
    base=$(awk '/^Package:/ {busybox=($2 == "busybox")}
        busybox && /^Installed-Time:/ {print $2; exit}' "$STATUS")
    [ -n "$base" ] || die "cannot determine base install time"
    vlog "base install time (busybox): $base ($(date -d "@$base" 2>/dev/null || echo '?'))"
    awk -v base="$base" '
        /^Package:/        {pkg=$2}
        /^Installed-Time:/ {if ($2 > base) print pkg}
    ' "$STATUS"
}

# Drop all names that appear in another installed package's Depends field.
filter_top_opkg() {
    awk '
        FNR == NR {
            if (/^Depends:/) {
                sub(/^Depends: */, "")
                n = split($0, a, /, */)
                for (i = 1; i <= n; i++) {
                    gsub(/ *\(.*/, "", a[i])   # strip version constraints
                    dep[a[i]]
                }
            }
            next
        }
        !($0 in dep)
    ' "$STATUS" "$1"
}

filter_top_apk() {
    while IFS= read -r pkg; do
        # A baked-in package removed since flashing has no installed reverse
        # dependencies. Without -i it still belongs in the manifest diff.
        if grep -Fqx -e "$pkg" "$work/live"; then
            apk info --rdepends "$pkg" > "$work/rdeps"
            # Ignore the heading and blank lines.
            count=$(awk 'NR > 1 && NF { n++ } END { print n+0 }' "$work/rdeps")
            if [ "$count" -gt 0 ]; then continue; fi
        elif [ "$?" -ne 1 ]; then
            die "cannot check installed package $pkg"
        fi
        printf '%s\n' "$pkg"
    done < "$1"
}

vlog "host: $(cat /etc/board.json 2>/dev/null | grep -o '"id":[^,]*' | head -1 || uname -n)"
vlog "release: $(. /etc/openwrt_release 2>/dev/null && echo "$DISTRIB_DESCRIPTION" || echo unknown)"
vlog "requested mode: $MODE, filter: ${FILTER:-all}, upgraded-filter: ${UPGRADED:-0}"

# OpenWrt >= 24.10 may use apk instead of opkg
if command -v apk >/dev/null 2>&1 && [ ! -x /bin/opkg ]; then
    manager=apk
    live=$APK_DB
    rom=$ROM_APK_DB
    [ "$MODE" != time ] || die "mode 'time' is not supported with apk (no install time recorded)"
else
    [ -f "$STATUS" ] || die "no opkg status file at $STATUS"
    manager=opkg
    live=$STATUS
    rom=$ROM_STATUS
fi
vlog "method: $manager, $MODE"

if [ "$MODE" != time ]; then
    read_names "$rom" "$work/rom"
    vlog "packages in rom image: $(wc -l < "$work/rom")"
fi
if [ "$MODE" != rom-manifest ] || [ "$INSTALLED_ONLY" = 1 ] || [ "$FILTER" = top ]; then
    read_names "$live" "$work/live"
    vlog "packages installed now: $(wc -l < "$work/live")"
fi

case $MODE in
    rom)
        awk 'NR==FNR {rom[$0];next} !($0 in rom)' "$work/rom" "$work/live" > "$work/raw"
        sort "$work/raw" > "$work/sorted" ;;
    rom-manifest)
        sort "$work/rom" > "$work/sorted" ;;
    time)
        opkg_time_names > "$work/raw"
        sort "$work/raw" > "$work/sorted" ;;
    time+rom-manifest)
        # apk has no install times. The union of the /rom diff and the ROM
        # names is the same as the union of live and ROM names.
        if [ "$manager" = opkg ]; then
            opkg_time_names > "$work/raw"
            sort -u "$work/raw" "$work/rom" > "$work/sorted"
        else
            sort -u "$work/live" "$work/rom" > "$work/sorted"
        fi ;;
esac

list=$work/sorted
if [ "$UPGRADED" = 1 ]; then
    printf '%s' "$BASELINE_B64" | base64 -d > "$work/base"
    [ -s "$work/base" ] || die "empty package baseline"
    vlog "filter: -u — dropping $(wc -l < "$work/base") packages in manifest"
    awk 'NR==FNR {base[$1];next} !($1 in base)' "$work/base" "$list" > "$work/custom"
    list=$work/custom
fi
case "$INSTALLED_ONLY:$MODE" in
    1:*rom-manifest)
        vlog "filter: -i — dropping packages not currently installed"
        awk 'NR==FNR {inst[$0];next} $0 in inst' "$work/live" "$list" > "$work/installed"
        list=$work/installed ;;
esac
if [ "$FILTER" = top ]; then
    vlog "filter: top — dropping packages required by other installed packages"
    "filter_top_$manager" "$list" > "$work/top"
    list=$work/top
fi
vlog "user-installed packages: $(wc -l < "$list")"
cat "$list"
REMOTE
}

PKGS=$(list_remote_packages "$@")
if [ -n "$PKGS" ]; then
    printf '%s\n' "$PKGS"
fi
