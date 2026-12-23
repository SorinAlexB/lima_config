#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NAME="${LIMA_INSTANCE:-opencrs}"
ARCHIVE="$(mktemp /tmp/lima_config.XXXXXX.tgz)"

cleanup() {
  rm -f "${ARCHIVE}"
}
trap cleanup EXIT

tar -C "${ROOT}" -czf "${ARCHIVE}" \
  --exclude .git \
  --exclude artifacts \
  --exclude __pycache__ \
  .

if limactl list --quiet | grep -qx "${NAME}"; then
  limactl start --tty=false "${NAME}"
else
  limactl start --name="${NAME}" --tty=false "${ROOT}/opencrs.yaml"
fi

limactl copy "${ARCHIVE}" "${NAME}:/tmp/lima_config.tgz"
limactl shell "${NAME}" -- sudo rm -rf /opt/lima_config
limactl shell "${NAME}" -- sudo mkdir -p /opt/lima_config
limactl shell "${NAME}" -- sudo tar -C /opt/lima_config -xzf /tmp/lima_config.tgz
limactl shell "${NAME}" -- sudo rm -f /tmp/lima_config.tgz
limactl shell "${NAME}" -- sudo chmod +x /opt/lima_config/provision.sh /opt/lima_config/scripts/opencrs-modules /opt/lima_config/scripts/start-vm.sh
limactl shell "${NAME}" -- /opt/lima_config/provision.sh --modules "$@"
