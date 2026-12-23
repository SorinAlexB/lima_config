#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
MODE="all"
PASSTHRU=()

usage() {
  printf '%s\n' "usage: provision.sh [--system|--modules|--all] [runner args]"
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --system)
      MODE="system"
      shift
      ;;
    --modules)
      MODE="modules"
      shift
      ;;
    --all)
      MODE="all"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      PASSTHRU+=("$1")
      shift
      ;;
  esac
done

resolve_target_user() {
  if [[ -n "${LIMA_CIDATA_USER:-}" ]] && getent passwd "${LIMA_CIDATA_USER}" >/dev/null; then
    printf '%s\n' "${LIMA_CIDATA_USER}"
    return
  fi
  if [[ "$(id -u)" -ne 0 ]]; then
    id -un
    return
  fi
  if [[ -n "${SUDO_USER:-}" && "${SUDO_USER}" != "root" ]]; then
    printf '%s\n' "${SUDO_USER}"
    return
  fi
  awk -F: '$3 >= 1000 && $3 < 65534 { print $1; exit }' /etc/passwd
}

TARGET_USER="$(resolve_target_user)"
TARGET_HOME="$(getent passwd "${TARGET_USER}" | cut -d: -f6)"
if ! [[ -n "${TARGET_USER}" && -n "${TARGET_HOME}" ]]; then
  printf '%s\n' "unable to resolve TARGET_USER and TARGET_HOME" >&2
  exit 1
fi

as_root() {
  if [[ "$(id -u)" -eq 0 ]]; then
    "$@"
  else
    sudo "$@"
  fi
}

as_target() {
  if [[ "$(id -un)" == "${TARGET_USER}" ]]; then
    "$@"
  else
    sudo -u "${TARGET_USER}" -H "$@"
  fi
}

pkg_installed() {
  dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q "install ok installed"
}

install_packages() {
  local missing=()
  local package
  for package in "$@"; do
    if ! pkg_installed "${package}"; then
      missing+=("${package}")
    fi
  done
  if [[ "${#missing[@]}" -eq 0 ]]; then
    return 0
  fi
  as_root apt-get update
  as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${missing[@]}"
}

ensure_docker_group() {
  if ! getent group docker >/dev/null 2>&1; then
    as_root groupadd docker
  fi
  if ! id -nG "${TARGET_USER}" | tr ' ' '\n' | grep -qx docker; then
    as_root usermod -aG docker "${TARGET_USER}"
  fi
}

start_docker() {
  if command -v systemctl >/dev/null 2>&1 && systemctl list-unit-files docker.service >/dev/null 2>&1; then
    as_root systemctl enable --now docker
    return 0
  fi
  if command -v service >/dev/null 2>&1; then
    as_root service docker start
    return 0
  fi
  printf '%s\n' "docker service manager is unavailable" >&2
  return 1
}

install_uv() {
  if [[ -x "${TARGET_HOME}/.local/bin/uv" ]]; then
    return 0
  fi
  as_target bash -lc 'curl -LsSf https://astral.sh/uv/install.sh | sh'
}

write_environment() {
  as_root tee /etc/profile.d/opencrs.sh >/dev/null <<'EOF'
export PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring
export DOCKER_BUILDKIT=1
export PATH="$HOME/.local/bin:$PATH"
EOF
}

setup_system() {
  if [[ "$(id -u)" -ne 0 ]] && ! command -v sudo >/dev/null 2>&1; then
    printf '%s\n' "root or sudo is required for system provisioning" >&2
    exit 1
  fi
  local kernel_headers
  kernel_headers="linux-headers-$(uname -r)"
  install_packages \
    git \
    build-essential \
    gcc-multilib \
    make \
    curl \
    wget \
    ca-certificates \
    python3 \
    python3-pip \
    python3-venv \
    python-is-python3 \
    docker.io \
    docker-compose-v2 \
    docker-buildx
  if pkg_installed "${kernel_headers}"; then
    :
  else
    as_root apt-get update
    if ! as_root env DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends "${kernel_headers}"; then
      install_packages linux-headers-generic
    fi
  fi
  install_uv
  as_target "${TARGET_HOME}/.local/bin/uv" python install 3.10 3.12
  ensure_docker_group
  start_docker
  write_environment
}

docker_ready() {
  docker info >/dev/null 2>&1
}

docker_permission_denied() {
  local output
  output="$(docker info 2>&1 || true)"
  [[ "${output}" == *"permission denied"* ]]
}

user_in_docker_group() {
  id -nG "${TARGET_USER}" | tr ' ' '\n' | grep -qx docker
}

resolve_kernel_path() {
  local release candidate
  if [[ -n "${KERNEL_PATH:-}" && -d "${KERNEL_PATH}" ]]; then
    printf '%s\n' "${KERNEL_PATH}"
    return 0
  fi
  release="$(uname -r)"
  candidate="/lib/modules/${release}/build"
  if [[ -d "${candidate}" ]]; then
    printf '%s\n' "${candidate}"
    return 0
  fi
  candidate="/usr/src/linux-headers-${release}"
  if [[ -d "${candidate}" ]]; then
    printf '%s\n' "${candidate}"
    return 0
  fi
  for candidate in /usr/src/linux-headers-*; do
    if [[ -d "${candidate}" ]]; then
      printf '%s\n' "${candidate}"
      return 0
    fi
  done
  return 1
}

setup_modules() {
  export PATH="${HOME}/.local/bin:${PATH}"
  export PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring
  export DOCKER_BUILDKIT=1
  export PYTHONPATH="${ROOT}${PYTHONPATH:+:${PYTHONPATH}}"
  local kernel_path
  if kernel_path="$(resolve_kernel_path)"; then
    export KERNEL_PATH="${kernel_path}"
  fi
  if ! docker_ready && ! docker_permission_denied; then
    start_docker
  fi
  if ! docker_ready && [[ "${OPENCRS_DOCKER_SG:-}" != "1" ]] && command -v sg >/dev/null 2>&1 && user_in_docker_group; then
    export OPENCRS_DOCKER_SG=1
    exec sg docker -c "$(printf '%q ' "${ROOT}/provision.sh" --modules "${PASSTHRU[@]}")"
  fi
  python3 -m opencrs_lima --manifest "${ROOT}/modules.json" "${PASSTHRU[@]}"
}

if [[ ! -f "${ROOT}/modules.json" && "${MODE}" != "modules" ]]; then
  MODE="system"
fi

if [[ "${MODE}" == "modules" && ! -f "${ROOT}/modules.json" ]]; then
  printf '%s\n' "modules.json is missing next to provision.sh" >&2
  exit 1
fi

case "${MODE}" in
  system)
    setup_system
    ;;
  modules)
    setup_modules
    ;;
  all)
    setup_system
    if [[ "$(id -un)" != "${TARGET_USER}" ]]; then
      as_target env \
        OPENCRS_INCLUDE_DATASET="${OPENCRS_INCLUDE_DATASET:-}" \
        OPENCRS_MODULES="${OPENCRS_MODULES:-}" \
        OPENCRS_SKIP_MODULES="${OPENCRS_SKIP_MODULES:-}" \
        OPENCRS_ROOT="${OPENCRS_ROOT:-}" \
        KERNEL_PATH="${KERNEL_PATH:-}" \
        "${ROOT}/provision.sh" --modules "${PASSTHRU[@]}"
    else
      setup_modules
    fi
    ;;
esac
