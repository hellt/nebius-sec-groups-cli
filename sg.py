#!/usr/bin/env -S uv run --managed-python --script
"""Show the effective security groups of a VM's network interface.

Resolves a compute instance by name, reads the *effective* (status) security
group memberships of the requested interface — including implicit default
memberships — and renders them with their parameters in a rich table.

Uses the Nebius internal private API through the authenticated `npc` or
`nebius` CLI (JSON output), so no separate credentials or code generation are
needed.

Usage:
    uv run sg.py --vm <VM_NAME> [--interface eth0]
    uv run sg.py --vm <VM_NAME> --no-rules   # skip the rules table
    uv run sg.py --cli nebius --vm <VM_NAME>  # select the Nebius CLI
    uv run sg.py                             # pick the VM interactively
"""
# /// script
# requires-python = ">=3.11"
# dependencies = [
#     "typer>=0.12",
#     "rich>=13.7",
#     "pyyaml>=6.0",
# ]
# ///

import json
import os
import select
import subprocess
import sys
import termios
import tty
from pathlib import Path
from shutil import which
from typing import Literal, Optional

import typer
import yaml
from rich.console import Console, Group
from rich.live import Live
from rich.prompt import Prompt
from rich.table import Table
from rich.text import Text

CLI_CONFIG = Path.home() / ".config" / "newbius" / "config.yaml"

app = typer.Typer(add_completion=False, rich_markup_mode="rich")
console = Console()
err_console = Console(stderr=True)


def resolve_cli(cli: Optional[str]) -> str:
    """Return the requested CLI, or auto-detect npc before nebius."""
    candidates = [cli] if cli else ["npc", "nebius"]
    for candidate in candidates:
        if which(candidate):
            return candidate
    if cli:
        err_console.print(f"[red]{cli} CLI not found in PATH.[/red]")
    else:
        err_console.print("[red]Neither npc nor nebius CLI found in PATH.[/red]")
    raise typer.Exit(1)


def nebius_cli(cli: str, profile: str, *args: str) -> dict:
    """Run the selected Nebius CLI and return its parsed JSON output."""
    cmd = [cli, "--profile", profile, *args, "--format", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err_console.print(f"[red]{cli} failed:[/red] {' '.join(args)}")
        err_console.print(proc.stderr.strip() or proc.stdout.strip())
        raise typer.Exit(1)
    out = proc.stdout.strip()
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        # Tolerate any leading non-JSON chatter by taking text from the first '{'.
        start = out.find("{")
        if start >= 0:
            try:
                return json.loads(out[start:])
            except json.JSONDecodeError:
                pass
        err_console.print(f"[red]Could not parse {cli} JSON output.[/red]")
        raise typer.Exit(1)


def profile_parent_id(profile: str) -> Optional[str]:
    """Parent (project) recorded for the profile in the CLI config, if any."""
    try:
        config = yaml.safe_load(CLI_CONFIG.read_text())
        return (config.get("profiles") or {}).get(profile, {}).get("parent-id")
    except (OSError, yaml.YAMLError):
        return None


def list_vm_names(cli: str, profile: str, project: str) -> list[str]:
    """Names of all compute instances in the project."""
    data = nebius_cli(cli, profile, "compute", "instance", "list", "--parent-id", project)
    return [i["metadata"]["name"] for i in data.get("items") or []]


def choose_vm(cli: str, profile: str, project: str) -> str:
    """Interactively pick a VM from the project's instances."""
    names = list_vm_names(cli, profile, project)
    if not names:
        err_console.print("[red]No compute instances found in the project.[/red]")
        raise typer.Exit(1)
    if len(names) == 1:
        console.print(f"Only one instance in the project, using [bold]{names[0]}[/bold].")
        return names[0]
    return select_vm(names)


SELECTOR_ROWS = 15  # max VM rows shown at once in the interactive selector


def fuzzy_matches(query: str, name: str) -> bool:
    """True if every character of the query appears in name, in order (fzf-style)."""
    q, n = query.lower(), name.lower()
    pos = 0
    for ch in n:
        if pos < len(q) and ch == q[pos]:
            pos += 1
    return pos == len(q)


def _read_key(fd: int) -> str:
    """Read one keypress, decoding basic escape sequences (arrows)."""
    key = os.read(fd, 1).decode(errors="ignore")
    if key == "\x1b" and select.select([fd], [], [], 0.05)[0]:
        key += os.read(fd, 2).decode(errors="ignore")
    return key


def _render_selector(names: list[str], query: str, selected: int, offset: int) -> Group:
    """Render the search box and the visible slice of the numbered list."""
    table = Table.grid(padding=(0, 2))
    table.add_column(justify="right", style="dim")
    table.add_column()
    for pos, name in enumerate(names[offset : offset + SELECTOR_ROWS], start=offset):
        style = "bold reverse" if pos == selected else ""
        table.add_row(f"{pos + 1}", Text(name, style=style or None))
    search = Text.assemble(("Search: ", "bold cyan"), (query, "bold"), ("▏", "bold cyan"))
    footer = Text(
        "type to fuzzy-filter · ↑/↓ move · Enter select · Esc/Ctrl-C cancel",
        style="dim",
    )
    return Group(search, table, footer)


def select_vm(names: list[str]) -> str:
    """Interactive fuzzy-search VM selector; returns the chosen name."""
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        # Not a real terminal (piped/CI): plain numbered prompt.
        for idx, name in enumerate(names, 1):
            console.print(f"  [bold cyan]{idx}[/bold cyan]. {name}")
        choice = Prompt.ask(
            "Select VM",
            choices=[str(i) for i in range(1, len(names) + 1)],
            default="1",
            show_choices=False,
        )
        return names[int(choice) - 1]

    fd = sys.stdin.fileno()
    old_term = termios.tcgetattr(fd)
    query, selected, offset = "", 0, 0
    try:
        tty.setcbreak(fd)
        with Live(console=console, transient=True) as live:
            while True:
                filtered = [n for n in names if fuzzy_matches(query, n)]
                selected = min(selected, max(0, len(filtered) - 1))
                offset = max(0, min(offset, max(0, len(filtered) - SELECTOR_ROWS)))
                if selected < offset:
                    offset = selected
                if selected >= offset + SELECTOR_ROWS:
                    offset = selected - SELECTOR_ROWS + 1
                live.update(_render_selector(filtered, query, selected, offset), refresh=True)
                key = _read_key(fd)
                if key in ("\r", "\n"):
                    if filtered:
                        return filtered[selected]
                elif key in ("\x03", "\x1b"):  # Ctrl-C / Esc
                    console.print("[red]Cancelled.[/red]")
                    raise typer.Exit(1)
                elif key in ("\x1b[A", "\x10"):  # Up arrow / Ctrl-P
                    selected = (selected - 1) % max(1, len(filtered))
                elif key in ("\x1b[B", "\x0e"):  # Down arrow / Ctrl-N
                    selected = (selected + 1) % max(1, len(filtered))
                elif key in ("\x7f", "\x08"):  # Backspace
                    query, selected = query[:-1], 0
                elif key == "\x15":  # Ctrl-U clears the query
                    query, selected = "", 0
                elif len(key) == 1 and key.isprintable():
                    query, selected = query + key, 0
    finally:
        termios.tcsetattr(fd, termios.TCSADRAIN, old_term)


def rule_peer(rule: dict, sg_names: dict[str, str]) -> str:
    """Human-readable peer for a rule, from its resolved status side."""
    direction = (rule.get("status") or {}).get("direction", "").lower()
    status = rule.get("status") or {}
    side = status.get("source") if direction == "ingress" else status.get("destination")
    if not side:
        side = (rule.get("spec") or {}).get("ingress" if direction == "ingress" else "egress") or {}
    sg_id = side.get("security_group_id") or side.get("source_security_group_id") or side.get("destination_security_group_id")
    if sg_id:
        return sg_names.get(sg_id, sg_id)
    cidrs = side.get("cidrs") or side.get("source_cidrs")
    if cidrs:
        return ", ".join(cidrs)
    return "any"


@app.command()
def main(
    vm: Optional[str] = typer.Option(
        None, "--vm", "-v", help="Compute instance name; if omitted, choose interactively"
    ),
    interface: str = typer.Option(
        "eth0", "--interface", "-i", help="Network interface name, e.g. eth0"
    ),
    profile: str = typer.Option("tp-rd-beta1", "--profile", "-p", help="CLI profile to use"),
    cli: Optional[Literal["npc", "nebius"]] = typer.Option(
        None, "--cli", help="CLI to use (default: auto-detect npc, then nebius)"
    ),
    project: Optional[str] = typer.Option(
        None, "--project", help="Parent project ID (defaults to the profile's parent-id)"
    ),
    show_rules: bool = typer.Option(
        True,
        "--rules/--no-rules",
        help="List all rules across the SGs in stateless/stateful tables, sorted by direction and effective priority (default: on)",
    ),
):
    cli = resolve_cli(cli)
    project = project or profile_parent_id(profile)
    if not project:
        err_console.print(
            "[red]No --project given and the profile has no parent-id in the CLI config.[/red]"
        )
        raise typer.Exit(1)

    vm = vm or choose_vm(cli, profile, project)

    instance = nebius_cli(
        cli,
        profile,
        "compute",
        "instance",
        "get-by-name",
        "--name",
        vm,
        "--parent-id",
        project,
    )
    interfaces = (instance.get("status") or {}).get("network_interfaces") or []
    iface = next((i for i in interfaces if i.get("name") == interface), None)
    if iface is None:
        found = ", ".join(i.get("name", "?") for i in interfaces) or "none"
        err_console.print(
            f"[red]Interface '{interface}' not found on '{vm}'. Interfaces: {found}[/red]"
        )
        raise typer.Exit(1)

    effective_sgs = [sg["id"] for sg in iface.get("security_groups") or []]
    if not effective_sgs:
        err_console.print(
            "[yellow]No security groups attached (not even implicitly); "
            "traffic policy is decided elsewhere.[/yellow]"
        )
        raise typer.Exit(0)

    # Fetch parameters and rules of every effective SG.
    sg_params: dict[str, dict] = {}
    sg_rules: dict[str, list] = {}
    for sg_id in effective_sgs:
        sg_params[sg_id] = nebius_cli(
            cli, profile, "vpc", "security-group", "get", "--id", sg_id
        )
        sg_rules[sg_id] = (
            nebius_cli(
                cli,
                profile,
                "vpc",
                "security-rule",
                "list",
                "--parent-id",
                sg_id,
                "--all",
            ).get("items")
            or []
        )
    sg_names = {sid: p["metadata"]["name"] for sid, p in sg_params.items()}

    # Resolve names for peer groups referenced by rules but not attached here.
    for rules in sg_rules.values():
        for rule in rules:
            for side in (
                (rule.get("status") or {}).get("source") or {},
                (rule.get("status") or {}).get("destination") or {},
            ):
                peer = side.get("security_group_id")
                if peer and peer not in sg_names:
                    try:
                        sg_names[peer] = nebius_cli(
                            cli, profile, "vpc", "security-group", "get", "--id", peer
                        )["metadata"]["name"]
                    except typer.Exit:
                        sg_names[peer] = peer

    # --- Interface summary -------------------------------------------------
    subnet_id = iface.get("subnet_id")
    subnet_label = network_label = "-"
    if subnet_id:
        subnet = nebius_cli(cli, profile, "vpc", "subnet", "get", "--id", subnet_id)
        subnet_label = f"{subnet['metadata']['name']} ({subnet_id})"
        network_id = (subnet.get("spec") or {}).get("network_id")
        if network_id:
            network = nebius_cli(cli, profile, "vpc", "network", "get", "--id", network_id)
            network_label = f"{network['metadata']['name']} ({network_id})"

    summary = Table(
        title=f"Effective security groups on {vm} / {interface}",
        show_header=False,
    )
    summary.add_row("Profile", profile)
    summary.add_row("Instance", instance["metadata"]["id"])
    summary.add_row("Interface", iface.get("name"))
    summary.add_row("IP", (iface.get("ip_address") or {}).get("address", "-"))
    summary.add_row("Subnet", subnet_label)
    summary.add_row("Network", network_label)
    summary.add_row("Security groups (effective)", str(len(effective_sgs)))
    console.print(summary)

    # --- Security group parameters table -----------------------------------
    table = Table(title="Effective security groups")
    for col in (
        "Security group",
        "ID",
        "Managed",
        "Default",
        "State",
        "Network",
        "Rules (in/out)",
        "Created",
    ):
        table.add_column(col, overflow="fold")
    for sg_id in effective_sgs:
        p = sg_params[sg_id]
        meta, spec, status = p["metadata"], p.get("spec") or {}, p.get("status") or {}
        rules = sg_rules[sg_id]
        n_in = sum(
            1
            for r in rules
            if ((r.get("status") or {}).get("direction") or "").lower() == "ingress"
        )
        table.add_row(
            meta["name"],
            sg_id,
            "yes" if spec.get("managed") else "no",
            "yes" if status.get("default") else "no",
            status.get("state", "?"),
            spec.get("network_id", "?"),
            f"{n_in} in / {len(rules) - n_in} out",
            meta.get("created_at", "?")[:10],
        )
    console.print(table)

    # --- Optional: rules split into stateless and stateful tables ----------
    if show_rules:
        rows = []
        for sg_id in effective_sgs:
            for rule in sg_rules[sg_id]:
                spec, status = rule.get("spec") or {}, rule.get("status") or {}
                ports = ", ".join(
                    str(p)
                    for p in (spec.get("egress") or spec.get("ingress") or {}).get(
                        "destination_ports", []
                    )
                    or (status.get("destination") or {}).get("ports", [])
                )
                rows.append(
                    (
                        status.get("effective_priority", "?"),
                        (status.get("direction") or "?").lower(),
                        spec.get("access", "?"),
                        spec.get("protocol", "?"),
                        ports or "any",
                        rule_peer(rule, sg_names),
                        spec.get("type", "?").lower(),
                        rule["metadata"]["name"],
                        sg_names[sg_id],
                    )
                )

        def render_rules(title: str, subset: list) -> None:
            if not subset:
                console.print(f"No {title.split()[0]} rules")
                return
            sort_key = lambda r: (
                0 if r[1] == "ingress" else 1,      # ingress before egress
                (isinstance(r[0], str), r[0]),        # then effective priority
            )
            rules_table = Table(title=title)
            for col in (
                "Eff. prio",
                "Dir",
                "Action",
                "Proto",
                "Ports",
                "Peer",
                "Rule",
                "Group",
            ):
                rules_table.add_column(col, overflow="fold")
            for row in sorted(subset, key=sort_key):
                peer = Text("any", style="red") if row[5] == "any" else str(row[5])
                rules_table.add_row(*map(str, row[:5]), peer, *map(str, row[7:]))
            console.print(rules_table)

        stateless = [r for r in rows if r[6] == "stateless"]
        stateful = [r for r in rows if r[6] != "stateless"]
        render_rules("Stateless rules, by direction and priority", stateless)
        render_rules("Stateful rules, by direction and priority", stateful)
        console.print(
            "Evaluation is ascending effective priority, first match wins, "
            "implicit deny when nothing matches."
        )


if __name__ == "__main__":
    app()
