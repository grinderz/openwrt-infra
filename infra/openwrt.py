"""Limit pyinfra to the exact SSH alias selected by the Make target."""

import os

from inventory import select_host

openwrt = select_host(os.environ['OPENWRT_CONFIG'], os.environ['OPENWRT_TARGET'])
