# Shared helpers for the scripts in this repo — source, do not execute:
#   . "$(dirname "$0")/lib.sh"
# Note: the remote heredoc parts of the scripts run on the device where this
# file does not exist, so they carry their own copies of vlog/die.
# shellcheck shell=sh

vlog() {
    if [ "${VERBOSE:-0}" = 1 ]; then
        echo "# $*" >&2
    fi
}

die() {
    echo "ERROR: $*" >&2
    exit 1
}

# Default config of a script when -c is not given:
# $XDG_CONFIG_HOME/openwrt-infra/scripts/<name>.conf (chezmoi renders these from
# the router inventory in its private toml); $1 = name without .conf
default_config() {
    echo "${XDG_CONFIG_HOME:-$HOME/.config}/openwrt-infra/scripts/$1.conf"
}

# Check that a config file exists and source it; $1 = path
load_config() {
    [ -f "$1" ] || die "config file '$1' not found"
    # '.' looks a bare file name up in PATH, not in the cwd (bash in POSIX
    # mode has no cwd fallback): anchor it
    case $1 in
        */*) ;;
        *)   set -- "./$1" ;;
    esac
    # shellcheck disable=SC1090
    . "$1"
}

# Ensure the value is a non-negative integer; $1 = name for the error message,
# $2 = value
check_uint() {
    case $2 in
        ''|*[!0-9]*) die "$1 must be a number (got '$2')" ;;
    esac
}

# Both scripts accept the same positive timeouts in seconds. Zero would
# disable curl's or GNU timeout's time limit.
configure_timeouts() {
    CONNECT_TIMEOUT=${CONNECT_TIMEOUT-5}
    DOWNLOAD_TIMEOUT=${DOWNLOAD_TIMEOUT-30}
    SSH_COMMAND_TIMEOUT=${SSH_COMMAND_TIMEOUT-3600}
    check_uint CONNECT_TIMEOUT "$CONNECT_TIMEOUT"
    check_uint DOWNLOAD_TIMEOUT "$DOWNLOAD_TIMEOUT"
    check_uint SSH_COMMAND_TIMEOUT "$SSH_COMMAND_TIMEOUT"
    [ "$CONNECT_TIMEOUT" -gt 0 ] || die "CONNECT_TIMEOUT must be positive"
    [ "$DOWNLOAD_TIMEOUT" -gt 0 ] || die "DOWNLOAD_TIMEOUT must be positive"
    [ "$SSH_COMMAND_TIMEOUT" -gt 0 ] || die "SSH_COMMAND_TIMEOUT must be positive"
    export CONNECT_TIMEOUT DOWNLOAD_TIMEOUT SSH_COMMAND_TIMEOUT
}

# Check the local timer before starting SSH. Offline previews and local
# package baselines never need it. Each invocation gets its own deadline.
run_timed_ssh() {
    ssh_timer=$(command -v timeout || command -v gtimeout) \
        || die "GNU timeout or gtimeout is required for SSH backups"

    # Keep SSH in the foreground so it can prompt for a key passphrase on /dev/tty.
    "$ssh_timer" --foreground --kill-after=5 "$SSH_COMMAND_TIMEOUT" ssh "$@" || {
        ssh_status=$?
        case $ssh_status in
            124|137)
                # Exit even inside a retry loop or a best-effort probe.
                echo "ERROR: SSH command timed out after ${SSH_COMMAND_TIMEOUT}s" >&2
                exit "$ssh_status" ;;
        esac
        return "$ssh_status"
    }
}
