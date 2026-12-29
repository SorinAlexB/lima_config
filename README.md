# lima_config

OS-agnostic Lima VM and idempotent OpenCRS provisioning for macOS, Linux, and Windows.

The guest is Ubuntu 24.04 LTS on `x86_64` with a 4 GiB memory limit and a 60 GiB sparse disk. OpenCRS modules are cloned and built from a single registry, `modules.json`.

## File map

| Path | Role |
| --- | --- |
| `opencrs.yaml` | Lima VM definition |
| `modules.json` | Module registry: repos, branches, dependencies, clone options, build steps |
| `provision.sh` | Idempotent system setup and module runner entrypoint |
| `opencrs_lima/` | Manifest parser, dependency ordering, module runner, PASS/FAIL/SKIP reports |
| `scripts/opencrs-modules` | CLI wrapper around `python3 -m opencrs_lima` |
| `scripts/start-vm.sh` | Starts the VM, copies this repository to `/opt/lima_config`, and runs module setup |
| `scripts/validate-yaml.py` | YAML/JSON and Lima key checks |
| `tests/` | Manifest and runner behavior tests |
| `.github/workflows/ci.yml` | Static checks plus Lima VM module builds |

## Host setup

OpenCRS builds i386 ELF binaries, 32-bit Ubuntu 18.04 images, AFL++ i386 QEMU, QBDI, and amd64 radare2. The guest architecture is therefore `x86_64` on every host.

### macOS (Intel)

```bash
brew install lima
./scripts/start-vm.sh
limactl shell opencrs
```

### macOS (Apple Silicon)

Install Lima the same way. The VM is still `x86_64`, so QEMU emulates the guest. First boot, Docker image builds, and fuzzing are slower than on Intel. Give the host enough free disk for the sparse 60 GiB image and the OpenCRS containers.

```bash
brew install lima
./scripts/start-vm.sh
limactl shell opencrs
```

### Linux (QEMU + OVMF + KVM)

```bash
sudo apt-get update
sudo apt-get install -y qemu-system-x86 qemu-utils ovmf
VERSION=v2.3.1
curl -fsSL "https://github.com/lima-vm/lima/releases/download/${VERSION}/lima-${VERSION#v}-Linux-$(uname -m).tar.gz" | sudo tar Cxz /usr/local
curl -fsSL "https://github.com/lima-vm/lima/releases/download/${VERSION}/lima-additional-guestagents-${VERSION#v}-Linux-$(uname -m).tar.gz" | sudo tar Cxz /usr/local
sudo usermod -aG kvm "$USER"
./scripts/start-vm.sh
limactl shell opencrs
```

KVM is used when `/dev/kvm` is available. Without KVM, Lima falls back to software emulation.

### Windows (Lima)

```powershell
winget install Lima.Lima
bash ./scripts/start-vm.sh
limactl shell opencrs
```

### Windows (WSL2 / Ubuntu)

WSL2 Ubuntu hosts can run the same provisioning script without Lima:

```bash
sudo apt-get update
sudo apt-get install -y git
git clone https://github.com/SorinAlexB/lima_config.git
cd lima_config
./provision.sh
```

`provision.sh` installs packages, adds the target user to the `docker` group, and uses `sg docker` when the current session does not yet have Docker access. It never changes permissions on `/var/run/docker.sock`.

## Launch and lifecycle

```bash
./scripts/start-vm.sh
limactl shell opencrs
limactl stop opencrs
limactl delete opencrs
```

Inside the guest, modules land in `~/open-crs`. Re-running setup is safe:

```bash
/opt/lima_config/provision.sh --modules
```

On a native Ubuntu or WSL2 host, from this repository:

```bash
./provision.sh
./provision.sh --modules
./scripts/opencrs-modules --dry-run
```

Reports are written to `~/open-crs/module-report.txt` and `~/open-crs/module-report.json`. Per-module logs are in `~/open-crs/logs/`.

## Modifier guide

### Change disk, RAM, or base image

Edit `opencrs.yaml`:

- `memory` sets the RAM limit
- `disk` sets the sparse disk limit
- `base` selects the Lima image template
- `arch` must stay `x86_64` for the current OpenCRS i386/amd64 toolchain

Keep host paths out of the YAML. `scripts/start-vm.sh` copies this repository into the guest at `/opt/lima_config`. Lima `probes` require `docker` and `uv` after system provisioning, so `limactl start` fails if that setup did not finish.

### Add, remove, reorder, or toggle a module

Edit only `modules.json`.

Each module record needs:

- `id`, `repo`, `branch`
- `depends_on`
- `enabled`
- `clone` options such as `recurse_submodules` or `depth`
- `steps` with actions `docker_build`, `docker_compose_build`, `make`, or `command`

To add a module, append a record and list any sibling dependencies. The runner topologically sorts `depends_on`, so registry order is for humans; helpers still build first.

To remove a module, delete its record and drop it from other modules' `depends_on` lists.

To disable a module without deleting it, set `"enabled": false`.

To keep a large optional clone out of default runs, set `"optional": true` and `"enable_env": "OPENCRS_INCLUDE_DATASET"`. `opencrs_dataset` uses that flag and a shallow clone.

Runtime selection:

```bash
OPENCRS_MODULES=dataset,commons ./scripts/opencrs-modules
OPENCRS_SKIP_MODULES=vm_tracers ./scripts/opencrs-modules
OPENCRS_INCLUDE_DATASET=1 ./scripts/opencrs-modules
./scripts/opencrs-modules --modules dataset --skip vm_tracers --dry-run
```

Selecting a module also selects its dependencies. A failed module marks dependents as FAIL. The process exits non-zero if any enabled module fails.

`uv` is the OpenCRS Python and toolchain standard on the VM. Provisioning installs `uv` and uses it to provide Python 3.10 and 3.12. Lima probes check `docker` and `uv`.

Poetry is a temporary compatibility shim for unmodified OpenCRS repositories that still ship `pyproject.toml` Poetry projects. Those repositories run Poetry only through `modules.json` commands such as `uvx --from poetry==1.8.5 poetry install --only main`. The VM definition, `provision.sh`, and `opencrs_lima` runner do not install Poetry and do not depend on it.

To drop Poetry for a module after that repository migrates to `uv`, edit only that module's `steps` in `modules.json`. Replace the `uvx --from poetry==1.8.5 poetry ...` commands with the repository's `uv` commands, for example `uv sync` and `uv run ...`. No `opencrs.yaml` or VM redesign is required. When every module has migrated, no Poetry commands remain in `modules.json`.

`PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring` is set for module commands. `{python:3.10}` and `{python:3.12}` in command argv expand through `uv python find`.

`signature_generation` compiles the kernel module with `make` in `dev/kernel-space`. When `/lib/modules/$(uname -r)/build` is missing, provisioning sets `KERNEL_PATH` to an available headers tree. The runner sets `PWD` to the step workdir so kernel Makefiles that use `M=$(PWD)` compile in that directory. Provisioning and CI never run `insmod`.

Commons Docker builds run from the commons checkout, matching the repository README paths `commons/ghidra/docker` and `commons/qbdi/docker`. Provisioning installs `docker-buildx` and sets `DOCKER_BUILDKIT=1` so images that use BuildKit Dockerfile features can build.

### How CI validates changes

`.github/workflows/ci.yml` runs on every push and pull request.

Job 1 installs Lima, QEMU, `uv`, and validators, then runs:

- `limactl validate ./opencrs.yaml`
- `shellcheck` on `provision.sh`, `scripts/opencrs-modules`, and `scripts/start-vm.sh`
- YAML/JSON validation
- `python3 -m unittest discover -s tests -v`

Job 2 reclaims runner disk, installs Lima v2.3.1 with QEMU and OVMF, enables `/dev/kvm` when present, runs `scripts/start-vm.sh` to boot the guest and build OpenCRS modules, writes the per-module report to the GitHub step summary, and uploads logs as `opencrs-lima-logs`. The fail-gate step runs with `if: always()` and fails cleanly when `module-report.json` is missing or empty.

`OPENCRS_INCLUDE_DATASET` stays unset in CI so the 54k-ELF dataset is skipped unless a workflow or local run opts in.
