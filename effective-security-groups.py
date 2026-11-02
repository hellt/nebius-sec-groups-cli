#!/usr/bin/env -S uv run --managed-python --script
"""Show the effective security groups of a VM's network interface.

Resolves a compute instance by name, reads the *effective* (status) security
group memberships of the requested interface — including implicit default
memberships — and renders them with their parameters in a rich table.

Uses the Nebius internal private API through the authenticated `npc` CLI
(JSON output), so no separate credentials or code generation are needed.

Usage:
    uv run effective-security-groups.py <VM_NAME> [INTERFACE]
    uv run effective-security-groups.py <VM_NAME> [INTERFACE] --rules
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
import subprocess
import sys
from pathlib import Path
from typing import Optional

import typer
import yaml
from rich.console import Console
from rich.table import Table

NPC_CONFIG = Path.home() / ".config" / "newbius" / "config.yaml"

app = typer.Typer(add_completion=False, rich_markup_mode="rich")
console = Console()
err_console = Console(stderr=True)


def npc(profile: str, *args: str) -> dict:
    """Run an npc command and return its parsed JSON output."""
    cmd = ["npc", "--profile", profile, *args, "--format", "json"]
    proc = subprocess.run(cmd, capture_output=True, text=True)
    if proc.returncode != 0:
        err_console.print(f"[red]npc failed:[/red] {' '.join(args)}")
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
        err_console.print("[red]Could not parse npc JSON output.[/red]")
        raise typer.Exit(1)


def profile_parent_id(profile: str) -> Optional[str]:
    """Parent (project) recorded for the profile in the npc config, if any."""
    try:
        config = yaml.safe_load(NPC_CONFIG.read_text())
        return (config.get("profiles") or {}).get(profile, {}).get("parent-id")
    except (OSError, yaml.YAMLError):
        return None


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
    vm: str = typer.Argument(..., help="Compute instance name (as shown in npc)"),
    interface: str = typer.Argument("eth0", help="Network interface name, e.g. eth0"),
    profile: str = typer.Option("tp-rd-beta1", "--profile", "-p", help="npc profile to use"),
    project: Optional[str] = typer.Option(
        None, "--project", help="Parent project ID (defaults to the profile's parent-id)"
    ),
    show_rules: bool = typer.Option(
        False, "--rules", help="Also list all rules across the SGs, sorted by effective priority"
    ),
):
    project = project or profile_parent_id(profile)
    if not project:
        err_console.print(
            "[red]No --project given and the profile has no parent-id in the npc config.[/red]"
        )
        raise typer.Exit(1)

    instance = npc(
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
        sg_params[sg_id] = npc(profile, "vpc", "security-group", "get", "--id", sg_id)
        sg_rules[sg_id] = (
            npc(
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
                        sg_names[peer] = npc(
                            profile, "vpc", "security-group", "get", "--id", peer
                        )["metadata"]["name"]
                    except typer.Exit:
                        sg_names[peer] = peer

    # --- Interface summary -------------------------------------------------
    summary = Table(
        title=f"Effective security groups on {vm} / {interface}",
        show_header=False,
    )
    summary.add_row("Instance", instance["metadata"]["id"])
    summary.add_row("Interface", iface.get("name"))
    summary.add_row("IP", (iface.get("ip_address") or {}).get("address", "-"))
    summary.add_row("Subnet", iface.get("subnet_id", "-"))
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

    # --- Optional: all rules sorted by effective priority ------------------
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
        rows.sort(key=lambda r: (isinstance(r[0], str), r[0]))
        rules_table = Table(title="Rules across attached groups, by effective priority")
        for col in (
            "Eff. prio",
            "Dir",
            "Action",
            "Proto",
            "Ports",
            "Peer",
            "Type",
            "Rule",
            "Group",
        ):
            rules_table.add_column(col, overflow="fold")
        for row in rows:
            rules_table.add_row(*map(str, row))
        console.print(rules_table)
        console.print(
            "Evaluation is ascending effective priority, first match wins, "
            "implicit deny when nothing matches."
        )


if __name__ == "__main__":
    app()
