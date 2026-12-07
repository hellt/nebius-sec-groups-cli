# vpc-sec-groups

A small utility to inspect the **effective security groups** of a VM's network
interface in Nebius VPC — including the implicit/default memberships you don't
see in the instance spec — and optionally dump every rule across those groups,
sorted by effective priority.

## How it works

The single script, `sg.py`, is a self-contained
[uv](https://docs.astral.sh/uv/) script (inline dependency metadata, no
venv setup needed). `pyproject.toml` also packages the same module as the
`vpc-sec-groups` command. It talks to the Nebius internal private API through the
authenticated `npc` CLI using `--format json`, so it needs no credentials of
its own — whatever profile `npc` already has configured works.

### Pipeline

1. **Resolve the project.** The parent (project) ID is taken from `--project`,
   or falls back to the `parent-id` recorded for the chosen profile in
   `~/.config/newbius/config.yaml`. If neither exists, the script exits.
2. **Resolve the VM.** Taken from `--vm`. If it's omitted (or empty), the
   script lists every instance in the project via
   `npc compute instance list` and shows an interactive TUI selector built
   from Rich primitives: a fuzzy search box (keyboard focus starts there)
   with a live-filtered numbered list — type to filter (fzf-style subsequence
   match), `↑`/`↓` to move, `Enter` to select, `Esc`/`Ctrl-C` to cancel;
   long lists scroll (15 rows at a time), with immediate redraws after
   keypresses. Without a TTY (piped stdin) it
   falls back to a plain numbered prompt, and with a single instance it's
   picked automatically. Otherwise
   `npc compute instance get-by-name --name <VM> --parent-id <project>`
   fetches the instance by name.
3. **Pick the interface.** The interface given on the command line
   (default `eth0`) is matched by name against
   `status.network_interfaces`. If it's missing, the script prints the
   available interface names and exits. Its subnet ID is resolved to a name
   with `npc vpc subnet get --id <SUBNET>`.
4. **Read effective SGs.** The IDs are taken from the interface's
   `status.network_interfaces[].security_groups` — this is the *effective*
   view (status), which includes default/implicit memberships, not just what
   the spec declares. If the list is empty, traffic policy is decided
   elsewhere and the script exits with a note.
5. **Fetch details per SG.** For each effective group:
   - `npc vpc security-group get --id <SG>` → parameters (managed, default,
     state, network, created_at, …)
   - `npc vpc security-rule list --parent-id <SG> --all` → all its rules.
6. **Resolve peer names.** Rules can reference other security groups as
   source/destination. Those peer IDs are resolved to names with extra
   `security-group get` calls; unresolved IDs are left as-is.
7. **Render** with [rich](https://github.com/Textualize/rich):
  - an interface summary table (npc profile, instance ID, IP, subnet shown as
    `name (ID)`, SG count),
   - a table of the effective security groups with their parameters,
   - **all rules across the attached groups, split into two tables** —
     one for stateless and one for stateful rules — each sorted by
     direction (ingress first) and then effective priority, showing action,
     protocol, ports, peer, rule and originating group, followed by a
     reminder of the evaluation semantics (ascending priority, first match
     wins, implicit deny). Shown by default; skip with `--no-rules`.

### Rule evaluation model

- Rules are evaluated in **ascending effective priority**; the **first match
  wins**.
- `effective_priority` is derived from the rule's declared `spec.priority`
  and the kind of rule/SG (e.g. managed mks rules land in the 1000-band,
  default security group rules in the 3000-band), so several rules can share
  the same value — it is a priority band, not a unique rank. Ties are
  unambiguous as long as the tied rules have the same action; the API does
  not expose a tie-breaker for `ALLOW`/`DENY` ties. The script's sort is
  stable, so rows with equal priority keep the API's list order.
- If no rule matches, traffic is **implicitly denied**.
- Ingress rules match on their *source* side, egress rules on their
  *destination* side; a side can be another security group (any port/protocol
  of an attached instance) or a set of CIDRs. When a side specifies neither,
  the script displays `any`, highlighted in red to indicate a very permissive
  peer.

## Installation

Once the package is published to PyPI, users can install it without installing
`uv` themselves:

```bash
curl -LsSf https://uvx.sh/vpc-sec-groups/install.sh | sh
vpc-sec-groups --vm <VM_NAME>
```

The `uvx.sh` installer installs `uv` automatically if it is missing, then
installs the command and its Python dependencies. Alternatively, users who
already have `uv` can run it without installing the command:

```bash
uvx vpc-sec-groups --vm <VM_NAME>
```

## Usage

From a source checkout:

```bash
uv run sg.py --vm <VM_NAME> [--interface <INTERFACE>]
uv run sg.py --vm <VM_NAME> --no-rules   # skip the rules table
uv run sg.py                             # pick the VM interactively
```

### Options

| Option | Default | Description |
| --- | --- | --- |
| `--vm`, `-v` | *(interactive selector)* | Compute instance name, as shown in `npc`; if omitted, an interactive fuzzy-search selector with numbered results is shown |
| `--interface`, `-i` | `eth0` | Network interface name |
| `--profile`, `-p` | `tp-rd-beta1` | `npc` profile to use |
| `--project` | profile's `parent-id` | Parent project ID |
| `--rules` / `--no-rules` | on | List all rules across the SGs in stateless/stateful tables, sorted by direction and effective priority |
| `--help` | — | Show the built-in help message |

### Examples

```bash
# Effective SGs and all rules of vm-1's default interface (eth0)
uv run sg.py --vm vm-1

# All rules on the second interface, with a specific profile
uv run sg.py --vm vm-1 -i eth1 -p my-profile --rules

# Explicit project ID instead of the profile's parent-id
uv run sg.py --vm vm-1 --project project-xxxx

# Built-in help
uv run sg.py --help
```

## Publishing

Increment `version` in `pyproject.toml` for each release, then build and
publish with PyPI credentials configured:

```bash
uv build
uv publish
```

Publishing makes the corresponding `https://uvx.sh/vpc-sec-groups/install.sh`
installer available; no additional `uvx.sh` configuration is needed.

## Requirements

- [uv](https://docs.astral.sh/uv/) when running from a source checkout or
  publishing; the `uvx.sh` installer handles it automatically for end users.
  In both cases it resolves `typer`, `rich`, and `pyyaml` and Python ≥ 3.11.
- The `npc` CLI, authenticated and configured
  (`~/.config/newbius/config.yaml`).

## Files

- `sg.py` — the whole tool
- `pyproject.toml` — package metadata and the `vpc-sec-groups` entry point
- `AGENTS.md` — agent rules; requires docs to be updated with every change
- `README.md` — this file
