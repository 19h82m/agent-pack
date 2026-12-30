"""The agent model guard denies general-purpose agents without a model and typed agents asked for a stronger one."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import agent_model_guard as guard


class AgentModelGuardTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("AGENT_PACK_MODEL_GUARD", None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        agents = self.root / ".claude/agents"
        agents.mkdir(parents=True)
        (agents / "explorer.md").write_text('---\nname: explorer\nmodel: "claude-haiku-5-5"\n---\nPrompt.\n')
        (agents / "reviewer.md").write_text("---\nname: reviewer\nmodel: claude-opus-5-5\n---\nPrompt.\n")
        (agents / "plain.md").write_text("---\nname: plain\n---\nmodel: haiku in the body does not count\n")

    def deny(self, **tool_input):
        return guard.reason({"tool_name": "Agent", "tool_input": tool_input}, self.root)

    def test_a_family_alias_in_the_agent_file_gives_its_tier(self):
        self.assertEqual(guard.strength("haiku"), 0)
        self.assertEqual(guard.strength("sonnet"), 1)
        self.assertEqual(guard.strength("opus"), 2)
        with tempfile.TemporaryDirectory() as folder:
            agents = Path(folder) / ".claude/agents"
            agents.mkdir(parents=True)
            (agents / "alias.md").write_text('---\nname: alias\nmodel: "haiku"\n---\nPrompt.\n')
            self.assertEqual(guard.configured_model("alias", Path(folder)), "haiku")
            event = {"tool_input": {"subagent_type": "alias", "model": "opus"}}
            self.assertIn("alias agent runs on haiku", guard.reason(event, Path(folder)))

    def test_general_purpose_needs_a_model(self):
        self.assertIn("explicit model", self.deny(prompt="x"))
        self.assertIn("explicit model", self.deny(subagent_type="general-purpose", prompt="x"))
        self.assertIsNone(self.deny(prompt="x", model="sonnet"))
        self.assertIsNone(self.deny(subagent_type="general-purpose", model="opus"))

    def test_typed_agents_never_get_a_stronger_model(self):
        self.assertIn("explorer agent runs on claude-haiku-5-5", self.deny(subagent_type="explorer", model="sonnet"))
        denied = self.deny(subagent_type="reviewer", model="fable")
        self.assertIn("no stronger than", denied)
        self.assertNotIn("weaker", denied)  # weaker than fable would allow a model above the agent's own
        self.assertIsNotNone(self.deny(subagent_type="explorer", model="something-new"))
        self.assertIsNone(self.deny(subagent_type="explorer", model="haiku"))
        self.assertIsNone(self.deny(subagent_type="explorer"))
        self.assertIsNone(self.deny(subagent_type="reviewer", model="sonnet"))
        self.assertIsNone(self.deny(subagent_type="reviewer", model="opus"))

    def test_forks_and_unknown_agents_are_allowed(self):
        self.assertIsNone(self.deny(subagent_type="fork", prompt="x"))
        self.assertIsNone(self.deny(subagent_type="Explore", model="opus"))
        self.assertIsNone(self.deny(subagent_type="plain", model="opus"))
        self.assertIsNone(self.deny(subagent_type="../reviewer", model="fable"))

    def test_the_env_turns_it_off(self):
        os.environ["AGENT_PACK_MODEL_GUARD"] = "0"
        self.assertIsNone(self.deny(prompt="x"))

    def run_hook(self, stdin):
        with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.argv", ["agent_model_guard.py", "--hook"]), patch.object(guard, "ROOT", self.root):
            self.assertEqual(guard.main(), 0)
        return json.loads(out.getvalue())

    def test_hook_output_denies_with_a_reason(self):
        output = self.run_hook(json.dumps({"tool_name": "Agent", "tool_input": {"prompt": "x"}}))["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PreToolUse")
        self.assertEqual(output["permissionDecision"], "deny")
        self.assertIn("model", output["permissionDecisionReason"])

    def test_pack_settings_call_it_before_agent_calls(self):
        settings = json.loads((Path(guard.__file__).resolve().parents[1] / ".claude/settings.json").read_text())
        found = {(event, entry.get("matcher")) for event, entries in settings["hooks"].items() for entry in entries
                 if any("scripts/agent_model_guard.py" in hook["command"] for hook in entry["hooks"])}
        self.assertEqual(found, {("PreToolUse", "Agent|Task")})

    def test_broken_input_never_blocks(self):
        for stdin in ("not json", "", "[]", '{"tool_input": "x"}', '{"tool_input": {"subagent_type": 3}}'):
            self.assertEqual(self.run_hook(stdin), {})


if __name__ == "__main__":
    unittest.main()
