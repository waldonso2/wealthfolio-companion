#!/usr/bin/env bash
# Install: run in the Proxmox host shell
#   bash -c "$(curl -fsSL https://raw.githubusercontent.com/waldonso2/wealthfolio-companion/main/ct/wealthfolio-companion.sh)"
# Update: run `update` in the container (it runs the installed companion-update).
#
# The engine comes from community-scripts/core; COMMUNITY_SCRIPTS_URL points it
# at this repository, so it loads install/wealthfolio-companion-install.sh
# from here. This script from main is the trust anchor of a new install (docs/OPERATIONS.md); once installed,
# `update` runs the installed, verified updater and nothing comes from a branch again (#146).
# The engine runs as root on the Proxmox host: it is pinned to a reviewed commit, not
# core's moving main branch, and set every run (the `update` command keeps the URL of
# the run that wrote it). .github/workflows/core-watch.yml reports newer commits.
export COMMUNITY_SCRIPTS_URL="${COMMUNITY_SCRIPTS_URL:-https://raw.githubusercontent.com/waldonso2/wealthfolio-companion/main}"
export COMMUNITY_SCRIPTS_CORE_URL="https://raw.githubusercontent.com/community-scripts/core/079776e8192b01544181d2673f008746c26c68bb"
source <(curl -fsSL "$COMMUNITY_SCRIPTS_CORE_URL/core/build.func")
# Copyright (c) 2026 waldonso2
# License: MIT | https://github.com/waldonso2/wealthfolio-companion/raw/main/LICENSE
# Source: https://github.com/waldonso2/wealthfolio-companion

APP="Wealthfolio-Companion"
var_tags="${var_tags:-finance;wealthfolio}"
var_cpu="${var_cpu:-1}"
var_ram="${var_ram:-512}"
var_disk="${var_disk:-2}"
var_os="${var_os:-debian}"
var_version="${var_version:-13}"
var_unprivileged="${var_unprivileged:-1}"
# Trust boundary (docs/OPERATIONS.md, #154): unprivileged, no bind mount, device, FUSE or TUN. Nesting stays on (the
# engine's default): Proxmox advises it for systemd 257 (Debian 13), and the units' namespace sandboxing needs it.
var_nesting="${var_nesting:-1}"
var_fuse="${var_fuse:-no}"
var_tun="${var_tun:-no}"
var_gpu="${var_gpu:-no}"

# The engine's banner says "Community Scripts" for a script it has no header of its own for (core.func
# get_header); the fallback is a plain variable read by header_info, so it is set here, after build.func.
_CS_FALLBACK_HEADER='
  ╭───────────────────────────╮
  │   Wealthfolio Companion   │
  ╰───────────────────────────╯'

header_info "$APP"
variables
color
catch_errors

function update_script() {
  header_info
  check_container_storage
  check_container_resources

  if [[ ! -e /opt/wealthfolio-companion/app ]]; then
    msg_error "No ${APP} Installation Found!"
    exit
  fi
  # The installed, verified updater does everything (setup.sh points `update` straight at it; this only runs when
  # the engine's entry point is called).
  exec /usr/local/bin/companion-update
}

start
build_container
description
# The container's notes and the message below name the address with IP and port.
HOST="$IP"
[[ "$HOST" == *:* ]] && HOST="[$HOST]"  # an IPv6 address goes in brackets in a URL
pct set "$CTID" -description "# Wealthfolio Companion

<https://${HOST}:8443> (IP ${IP}, port 8443)" </dev/null || msg_warn "The container's notes could not be set."

msg_ok "Completed successfully!\n"
echo -e "${CREATING}${GN}${APP} setup has been successfully initialized!${CL}"
# The one-time code for the first password (only this console shows it): without it nobody else in the
# network can choose the password before you do.
# stdin from /dev/null: the engine may run this with stdin closed, and systemd-run --pipe then fails with 208
# (EXIT_STDIN); a missing code must never fail the finished install - the line below says how to get it.
SETUP_CODE="$( (pct exec "$CTID" -- /usr/local/bin/companion-cli setup-code </dev/null 2>/dev/null || true) | sed -n 's/^Setup code.*: //p')"
echo -e "${INFO}${YW}Open the web UI and choose its password (the certificate comes from the container's own CA: confirm the browser warning once, or import /ca.crt):${CL}"
echo -e "${GATEWAY}${BGN}https://${HOST}:8443/setup-password?code=${SETUP_CODE}${CL}"
echo -e "${INFO}${YW}Setup code: ${SETUP_CODE:-run companion-cli setup-code in the container} (valid 24 h)${CL}"
