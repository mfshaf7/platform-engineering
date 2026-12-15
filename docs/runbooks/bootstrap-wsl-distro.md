# Bootstrap Fresh WSL Distro

## Purpose

This runbook defines the platform-managed path for replacing an unreliable WSL
distribution with a fresh one that can host both the OpenClaw host stack and
the local `k3s` control plane.

## Target Shape

The target distro must end up with:

- `systemd` enabled through `/etc/wsl.conf`
- the canonical `openclaw-host-bridge` checkout present at `/home/<platform-user>/projects/openclaw-host-bridge`
- the platform repo available to run Ansible playbooks
- local prod and stage policy/OpenClaw config files created outside Git
- `k3s` installed through the platform Ansible role

## Bootstrap Sequence

1. Create and launch the new Ubuntu WSL distro.
2. Clone:
   - `platform-engineering`
   - `openclaw-host-bridge`
3. Place the host-bridge checkout at `/home/<platform-user>/projects/openclaw-host-bridge` or override the
   Ansible variable if a different path is required.
4. Install the host runtime prerequisites needed by the bridge:
   - Node at the path configured by `openclaw_host_bridge_node_bin_dir`
   - local `policy.local.json`
   - local `openclaw.json`
   - local `policy.stage.local.json`
   - local `openclaw.stage.k3s.json`
   - set `channels.telegram.commands.native: true` in the stage OpenClaw config
     when stage Telegram-native operator commands such as `/platform` are part
     of the rehearsal surface
5. Confirm these paths exist before provisioning:
   - `{{ openclaw_host_bridge_root }}/scripts/run-openclaw-host-bridge-supervisor.sh`
   - `{{ openclaw_host_bridge_root }}/scripts/run-openclaw-host-recovery-supervisor.sh`
   - `{{ openclaw_host_bridge_config_path }}`
   - `{{ openclaw_openclaw_config_path }}`
   - `{{ openclaw_stage_host_bridge_config_path }}`
   - `{{ openclaw_stage_openclaw_config_path }}`
   - `{{ openclaw_host_bridge_node_bin_dir }}/node`
6. Run [ansible/playbooks/provision-wsl-host.yml](../../ansible/playbooks/provision-wsl-host.yml).
7. Restart the distro so WSL reloads `/etc/wsl.conf` with `systemd=true`.
8. Run [ansible/playbooks/provision-k3s-node.yml](../../ansible/playbooks/provision-k3s-node.yml).
9. Render the Windows bootstrap artifact with `make render-windows-bootstrap`.
   The committed default distro name is `Platform-Core`.
   If the actual distro name differs, pass an override such as
   `ANSIBLE_EXTRA_VARS="platform_windows_wsl_distro=Platform-Core"`.
10. Run the rendered PowerShell script on Windows to register the scheduled task.
11. Run `make verify-platform-host` and require a clean verification result.
12. Continue with [bootstrap-k3s.md](bootstrap-k3s.md) and then the remaining
   platform bootstrap flow.

For the current OpenClaw-specific host-stack rollout procedure that sits on top
of this shared bootstrap path, use
[../../products/openclaw/runbooks/host-stack-rollout.md](../../products/openclaw/runbooks/host-stack-rollout.md).

## Recovery Checkpoint For Interrupted First-Run

If the freshly created `Platform-Core` distro stalls during first-run setup and
subsequent `wsl.exe` access also blocks, stop before any additional migration
or cutover work and recover the distro first.

Required recovery sequence:

1. warn that the next step may disconnect the current session
2. run `wsl.exe --shutdown`
3. run `wsl.exe -l -v`
4. enter `Platform-Core` as `root`
5. create and configure the platform Linux user
6. resume this runbook at repository clone, local-config creation, and Ansible
   provisioning

Do not switch the canonical Linux identity away from the configured platform user.

Recommended pickup prompt before the shutdown step:

> Pickup point: `Platform-Core` first-run recovery. Next step is
> `wsl.exe --shutdown`, which may disconnect this session. After reconnect,
> re-check `wsl.exe -l -v`, enter `Platform-Core` as `root`, create/configure
> the platform user, and continue WSL bootstrap.

## Migration Safety Rules

- do not cut production traffic over to the new distro until `make verify-platform-host` passes
- bring the new platform host up in parallel first, then perform a controlled cutover, then cleanup
- the old runtime, including Docker-backed pieces, may be stopped or removed during controlled cutover if required for a clean migration
- if cutover fails, restore the previously healthy runtime path first and fix the new host after service is back

## Verification

Verify all of:

- `make verify-platform-host` passes
- `systemctl is-system-running` reports a valid `systemd` session
- `systemctl is-active openclaw-host-stack.target` reports `active`
- `systemctl is-active openclaw-host-bridge.service` reports `active`
- `systemctl is-active openclaw-host-recovery.service` reports `active`
- `kubectl get nodes` succeeds
- the host-bridge checkout contains the supervisor scripts
- the configured Node binary and all prod/stage local config files exist

## Notes

The platform repo does not commit local secret-bearing files for the host stack.
Those still need to be created inside the new distro before the stack is
started.

## Workstation memory budget and normal Console use

Set the Windows user's WSL memory ceiling for the installed RAM and measured
workload. The previous 20 GiB example was sized on a 48 GiB workstation. A
32 GiB host reached approximately 20 GiB of WSL working set during cold
startup, leaving only about 4 GiB available in Windows. For that host, use
14 GiB as a starting budget and retain 6 GiB swap. This limits WSL growth
while keeping room for Windows applications. It does not guarantee a specific
amount of free RAM. Verify startup and a serialized development build before
accepting a smaller budget. Check swap traffic, memory stalls, failed services
and Windows responsiveness during both. Restore the saved configuration and
reassess if workloads cannot run within the budget.

Preserve unrelated existing configuration. The memory entries are:

```ini
[wsl2]
memory=14GB
swap=6GB

[experimental]
autoMemoryReclaim=dropCache
```

The Console [complete-runtime procedure](../../products/governance-operations-console/runbooks/operate-complete-runtime.md#everyday-frontend-development-and-memory)
serves a prebuilt artifact and isolates development/compiler output. Required
backend services remain available. Use existing profile lifecycle controls only
for workloads verified unnecessary; do not shut down required dependencies to
make a memory graph look smaller.

Microsoft's installed WSL 3.0.3 [reclaim implementation](https://github.com/microsoft/WSL/blob/3.0.3/src/linux/init/util.cpp)
requires a two-minute CPU window at or below 0.5%. Reclaim is deferred while that
condition is unmet. DropCache is already the documented default; an explicit
entry records intended policy and is not proof of changed behavior. Compare
Linux active memory, reclaimable cache/pressure and Windows working set
separately. A single bounded diagnostic reclaim may test page-return behavior;
periodic cache flushing or restart loops are not the normal operating strategy.

Host configuration changes take effect only after the WSL VM restarts. Before
requesting that restart, finish exact source/acceptance and cleanup, retain the
current handoff and prove restart readiness. After restart, verify the actual
guest ceiling/swap, managed Console artifact, credential timer, backend owner
reads and Windows/Linux memory measurements. Keep the original configuration
backup and prior accepted artifact for rollback.

### Docker Desktop and WSL memory fragmentation

On a single-operator WSL workstation using Docker Desktop, a Windows client can
lose a connection when the kernel cannot allocate one contiguous 512 KiB
block. Check for an order-7 failure in `vmbus_alloc_ring` alongside
`hvs_probe` and inspect `/proc/buddyinfo`. A count of zero at order 7 and
above in every usable zone explains a failed allocation even with free memory.
Investigate disk errors, hardware errors and process crashes separately.

The opt-in check restores Linux defaults for proactive compaction (20) and
watermark boosting (15000) only when their values are zero. These controls
affect all distributions sharing the kernel. Compaction can add CPU work and
latency. Use this only when zero is unintended. The check preserves all
nonzero choices and never changes the WSL ceiling, swap, cache or network
defaults. See [Linux VM settings](https://docs.kernel.org/admin-guide/sysctl/vm.html)
and the [Docker Desktop report](https://github.com/docker/desktop-feedback/issues/809).

Record the current values. In a reviewed Platform checkout use the existing
WSL provisioning authority and limit the play to this host and tag.

```sh
sysctl vm.compaction_proactiveness vm.watermark_boost_factor
ANSIBLE_CONFIG="$PWD/ansible/ansible.cfg" ansible-playbook \
  -i ansible/inventory/hosts.ini ansible/playbooks/provision-wsl-host.yml \
  --limit openclaw-wsl --tags wsl_memory -e platform_wsl_memory_protection=true
systemctl is-enabled platform-wsl-memory.path platform-wsl-memory.service
systemctl is-active platform-wsl-memory.path
journalctl -b -u platform-wsl-memory.service
sysctl vm.compaction_proactiveness vm.watermark_boost_factor
```

At boot the one-shot service checks for an existing Docker socket. The path
unit watches for changes to `/run/docker.sock` including a later attachment.
The service requires WSL, the Desktop shared-socket directory and a Unix
socket. It never sends Docker commands. It exits after each check. Confirm
the values after the next real Docker startup. If Desktop resets a value
without recreating the socket, inspect the journal and run
`sudo systemctl start platform-wsl-memory.service` once after attachment.

For rollback disable both units with
`sudo systemctl disable --now platform-wsl-memory.path platform-wsl-memory.service`.
Remove only the two matching installed unit files in `/etc/systemd/system`,
run `sudo systemctl daemon-reload`, and restore the recorded values with
`sudo sysctl -w` only if they still match the applied settings. Omit the opt-in
on future runs. Without the opt-in the play leaves existing units alone.
