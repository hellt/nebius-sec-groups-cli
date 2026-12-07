import unittest
from unittest.mock import Mock, patch

import typer

import sg


class CliTests(unittest.TestCase):
    def test_auto_detection_prefers_npc(self):
        with patch("sg.which", side_effect=lambda name: f"/bin/{name}"):
            self.assertEqual(sg.resolve_cli(None), "npc")

    def test_auto_detection_falls_back_to_nebius(self):
        with patch("sg.which", side_effect=lambda name: "/bin/nebius" if name == "nebius" else None):
            self.assertEqual(sg.resolve_cli(None), "nebius")

    def test_explicit_selection_checks_only_requested_cli(self):
        with patch("sg.which", side_effect=lambda name: "/bin/npc" if name == "npc" else None) as which:
            self.assertEqual(sg.resolve_cli("npc"), "npc")
            which.assert_called_once_with("npc")
        with patch("sg.which", return_value=None):
            with self.assertRaises(typer.Exit):
                sg.resolve_cli("nebius")

    def test_no_cli_available_errors(self):
        with patch("sg.which", return_value=None):
            with self.assertRaises(typer.Exit):
                sg.resolve_cli(None)

    @patch("sg.subprocess.run")
    def test_command_uses_selected_cli(self, run):
        run.return_value = Mock(returncode=0, stdout='{"ok": true}', stderr="")
        self.assertEqual(sg.nebius_cli("nebius", "test", "version"), {"ok": True})
        run.assert_called_once_with(
            ["nebius", "--profile", "test", "version", "--format", "json"],
            capture_output=True,
            text=True,
        )


class RuleRenderingTests(unittest.TestCase):
    @patch("sg.resolve_cli", return_value="npc")
    @patch("sg.console.print")
    @patch("sg.nebius_cli")
    def test_empty_rule_categories_print_messages_instead_of_tables(
        self, nebius_cli, console_print, resolve_cli
    ):
        nebius_cli.side_effect = [
            {
                "metadata": {"id": "instance-1"},
                "status": {
                    "network_interfaces": [
                        {
                            "name": "eth0",
                            "subnet_id": "subnet-1",
                            "security_groups": [{"id": "sg-1"}],
                        }
                    ]
                },
            },
            {"metadata": {"name": "group-1"}},
            {"items": []},
            {
                "metadata": {"name": "subnet-1"},
                "spec": {"network_id": "network-1"},
            },
            {"metadata": {"name": "network-1"}},
        ]

        sg.main(
            vm="vm-1",
            interface="eth0",
            profile="test",
            cli="npc",
            project="project-1",
            show_rules=True,
        )

        output = [call.args[0] for call in console_print.call_args_list]
        self.assertIn("No Stateless rules", output)
        self.assertIn("No Stateful rules", output)
        titles = [getattr(item, "title", "") for item in output]
        self.assertNotIn("Stateless rules, by direction and priority", titles)
        self.assertNotIn("Stateful rules, by direction and priority", titles)


if __name__ == "__main__":
    unittest.main()
