#!/usr/bin/env bash
# Installs the service from a verified release; run by companion-update (#149), in two steps:
#   setup.sh build       the release's venv ($COMPANION_VENV) from its tree ($COMPANION_APP) and Scalable's CLI -
#                        before the switch, while the running version stays untouched
#   setup.sh configure   after the switch (app/ and venv/ point to the new release): user, key, certificate, units,
#                        commands, the data's settings and file modes. Idempotent.
# Keeps the service's key outside data/ (/etc/wealthfolio-companion, encrypted with systemd-creds where possible),
# and creates the TLS certificate.
set -euo pipefail
# The program (venv, app, bin) must be readable by the service user, whoever calls this: the console's root
# has 022, a systemd unit may have less. Secrets get their modes explicitly (mktemp, chmod, install -m).
umask 022

BASE=/opt/wealthfolio-companion
APP="${COMPANION_APP:-$BASE/app}"
VENV="${COMPANION_VENV:-$BASE/venv}"
USER_NAME=companion

build() {
# No way back to an older version unless asked for (VERSION=... update sets COMPANION_ALLOW_DOWNGRADE):
# an older release may lack a fix, and data a newer version wrote may not open in it (#88).
NEW_VERSION="$(sed -n 's/^version = "\(.*\)"$/\1/p' "$APP/pyproject.toml")"
# The newest of the versions given, PEP 440 pre-releases in their order (0.1.0a1 < 0.1.0b1 < 0.1.0rc1 < 0.1.0):
# for sort -V a tilde sorts before the end of a version.
newest() { printf '%s\n' "$@" | sed -E 's/(a|b|rc)([0-9]+)$/~\1\2/' | sort -V | tail -n 1 | tr -d '~'; }
if [[ -x "$BASE/venv/bin/wealthfolio-companion" && "${COMPANION_ALLOW_DOWNGRADE:-}" != 1 ]]; then
  OLD_VERSION="$("$BASE/venv/bin/wealthfolio-companion" --version 2>/dev/null || true)"
  if [[ -n "$OLD_VERSION" && "$(newest "$OLD_VERSION" "$NEW_VERSION")" != "$NEW_VERSION" ]]; then
    echo "Not going back from $OLD_VERSION to $NEW_VERSION - to do that on purpose: VERSION=$NEW_VERSION update" >&2
    exit 1
  fi
fi

# The release's own environment, next to its tree: the running version keeps its own until the switch.
# Only the locked versions (requirements.txt, with hashes): a package that was changed on PyPI,
# or a dependency nobody tested, is refused. The package itself is built with the locked
# setuptools, nothing else is fetched.
rm -rf "$VENV"
PIP=("$VENV/bin/pip" install --quiet --disable-pip-version-check --no-cache-dir)
if ! { python3 -m venv "$VENV" &&
  "${PIP[@]}" --require-hashes --only-binary :all: -r "$APP/requirements.txt" &&
  "${PIP[@]}" --no-deps --no-build-isolation "$APP" &&
  "$VENV/bin/wealthfolio-companion" --version >/dev/null; }; then
  rm -rf "$VENV"
  echo "Installing the Python packages failed - the running version stays." >&2
  echo "Free disk space: $(df -h "$BASE" | awk 'NR==2 {print $4}')" >&2
  exit 1
fi

# Scalable's official CLI (sc), used by the Scalable Capital adapter. Signature-
# checked; a failure only affects Scalable, so it doesn't stop the install.
"$VENV/bin/wealthfolio-companion" install-sc --dir "$BASE/bin" ||
  echo "Warning: the Scalable CLI could not be installed - Scalable Capital won't work until the next update." >&2
}

configure() {
id -u "$USER_NAME" >/dev/null 2>&1 || useradd --system --home-dir "$BASE" --shell /usr/sbin/nologin "$USER_NAME"
install -d -m 700 -o "$USER_NAME" -g "$USER_NAME" "$BASE/data"
chown -R "$USER_NAME:$USER_NAME" "$BASE/data"

ETC=/etc/wealthfolio-companion
# The console shows the address of the UI; agetty fills in the current IPv4 for \4.
mkdir -p /etc/issue.d && printf '%s\n' 'Wealthfolio Companion: https://\4:8443' >/etc/issue.d/wealthfolio-companion.issue
install -d -m 700 "$ETC" "$ETC/tls"

new_key() {
  "$BASE/venv/bin/python" -c 'import base64, secrets; print(base64.urlsafe_b64encode(secrets.token_bytes(32)).decode())'
}
remove() {
  shred -u "$1" 2>/dev/null || rm -f "$1"
}
# encrypt_key <file> <credential>: systemd-creds, with the TPM where there is one (#94), checked by decrypting;
# $ETC/key-protection says which (tpm2 or host).
encrypt_key() {
  local with=host
  if timeout 30 systemd-creds has-tpm2 >/dev/null 2>&1; then
    with=tpm2+host
  fi
  timeout 60 systemd-creds encrypt --with-key="$with" --name=companion-key "$1" "$2" 2>/dev/null &&
    timeout 60 systemd-creds decrypt --name=companion-key "$2" - 2>/dev/null | cmp -s - "$1" &&
    chmod 600 "$2" && echo "${with%+host}" >"$ETC/key-protection"
}
# store_key <file> <suffix>: $ETC/key.cred<suffix> (systemd-creds) or, where systemd-creds can't encrypt,
# $ETC/secret.key<suffix> (root-only). Prints the file it wrote.
store_key() {
  if [[ ! -f "$ETC/secret.key" ]] && encrypt_key "$1" "$ETC/key.cred$2"; then
    echo "$ETC/key.cred$2"
  else
    rm -f "$ETC/key.cred$2"
    install -m 600 "$1" "$ETC/secret.key$2"
    [[ -n "$2" ]] || echo "Note: systemd-creds can't encrypt here - the key is kept root-only in $ETC/secret.key." >&2
    echo "$ETC/secret.key$2"
  fi
}

# The service's key: never in data/. Encrypted with systemd-creds (bound to this
# container's host key), or root-only where systemd-creds can't encrypt; systemd
# hands it to the services at start.
if [[ ! -f "$ETC/key.cred" && ! -f "$ETC/secret.key" ]]; then
  KEY_TMP="$(mktemp -p "$ETC")"
  new_key >"$KEY_TMP"
  store_key "$KEY_TMP" "" || true
  remove "$KEY_TMP"
fi
# A key kept root-only because systemd-creds couldn't encrypt it then: moved as soon as it can (#94).
if [[ -f "$ETC/secret.key" && ! -f "$ETC/key.cred" ]]; then
  if encrypt_key "$ETC/secret.key" "$ETC/key.cred"; then
    remove "$ETC/secret.key"
    echo "The service's key is now encrypted with systemd-creds." >&2
  else
    rm -f "$ETC/key.cred"
  fi
fi
if [[ -f "$ETC/key.cred" ]]; then
  KEY_LINE="LoadCredentialEncrypted=companion-key:$ETC/key.cred"
  KEY_SOURCE=systemd-creds
  # Encrypted with the TPM (#94): the page Sicherheit says so; without one, a container backup holds the key.
  if [[ "$(cat "$ETC/key-protection" 2>/dev/null)" == tpm2 ]]; then
    KEY_SOURCE=systemd-creds-tpm2
  fi
else
  KEY_LINE="LoadCredential=companion-key:$ETC/secret.key"
  KEY_SOURCE=systemd
fi
for unit in wealthfolio-companion wealthfolio-companion-run; do
  install -d -m 755 "/etc/systemd/system/$unit.service.d"
  printf '[Service]\n%s\nEnvironment=COMPANION_KEY_SOURCE=%s\n' "$KEY_LINE" "$KEY_SOURCE" \
    >"/etc/systemd/system/$unit.service.d/10-key.conf"
done

# TLS for the web UI: a certificate from the container's own CA (limited to its name and addresses, #92),
# renewed when it runs out or an address changes - here and daily by wealthfolio-companion-cert.timer.
# More names or addresses: one per line in $ETC/tls/extra-names. A certificate of your own in $ETC/tls
# (cert.pem, key.pem) is kept.
"$BASE/venv/bin/wealthfolio-companion" renew-cert --dir "$ETC/tls" --no-restart

install -m 644 "$APP"/deploy/systemd/*.service "$APP"/deploy/systemd/*.timer /etc/systemd/system/
install -m 755 "$APP/deploy/companion-cli" /usr/local/bin/companion-cli
install -m 755 "$APP/deploy/companion-reset-password" /usr/local/bin/companion-reset-password
install -m 755 "$APP/deploy/companion-autoupdate" /usr/local/bin/companion-autoupdate
install -m 755 "$APP/deploy/companion-update" /usr/local/bin/companion-update
# `update` in the console runs the installed, verified updater - not the engine's script from a branch (#146).
UPDATE_TMP="$(mktemp /usr/bin/.update.XXXXXX)"
printf '#!/usr/bin/env bash\n# Written by Wealthfolio Companion (deploy/setup.sh): the installed, verified updater.\nexec /usr/local/bin/companion-update "$@"\n' >"$UPDATE_TMP"
chmod 755 "$UPDATE_TMP"
# A new inode (mv): the old `update` may be the script running right now.
mv -f "$UPDATE_TMP" /usr/bin/update
systemctl daemon-reload
systemctl enable -q --now wealthfolio-companion-cert.timer || true
# Every minute; it installs nothing until the page Updates switches it on.
systemctl enable -q --now wealthfolio-companion-update.timer || true
# At boot: undoes an update a power cut interrupted (only runs while update-pending exists).
systemctl enable -q wealthfolio-companion-update-recover.service || true

# The settings of a new installation and the file modes of the data.
timeout 900 /usr/local/bin/companion-cli migrate ||
  echo "Warning: setting up the data failed - see above." >&2
chown -R "$USER_NAME:$USER_NAME" "$BASE/data"
chmod -R u=rwX,go= "$BASE/data"
}

case "${1:-}" in
build) build ;;
configure) configure ;;
*)
  echo "usage: setup.sh build|configure - companion-update runs it (update in the console)" >&2
  exit 2
  ;;
esac
