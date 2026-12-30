"""The context hook asks for a handoff once per level in the main conversation, tells a subagent once to end with
STATUS: PARTIAL, and never blocks."""
import io
import json
import os
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import context_watch


def reply(tokens, sidechain=False):
    usage = {"input_tokens": 2, "cache_read_input_tokens": tokens - 2, "cache_creation_input_tokens": 0,
             "output_tokens": 0}
    return {"type": "assistant", "isSidechain": sidechain, "message": {"usage": usage}}


class ContextWatchTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"AGENT_PACK_CONTEXT_WINDOW": "400000"})
        env.start()
        self.addCleanup(env.stop)
        for key in ("AGENT_PACK_HANDOFF_AT", "AGENT_PACK_CONTEXT_WATCH", "AGENT_PACK_NEW_SESSION",
                    "AGENT_PACK_SUBAGENT_HANDOFF_AT", "AGENT_PACK_CONTEXT_HEADLESS"):
            os.environ.pop(key, None)
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        root = patch.object(context_watch, "ROOT", self.dir)
        root.start()
        self.addCleanup(root.stop)
        self.mode("manual")
        self.transcript = self.dir / "session.jsonl"
        self.session = f"s-{id(self)}"
        state = patch.object(context_watch.tempfile, "gettempdir", return_value=str(self.dir))
        state.start()
        self.addCleanup(state.stop)

    def write(self, *entries):
        with self.transcript.open("a") as stream:
            for entry in entries:
                stream.write(json.dumps(entry) + "\n")

    def event(self, **extra):
        return {"session_id": self.session, "transcript_path": str(self.transcript),
                "hook_event_name": "PostToolUse", **extra}

    def test_below_the_first_level_says_nothing(self):
        self.write(reply(150_000))
        self.assertIsNone(context_watch.context(self.event()))

    def test_default_levels_are_40_and_45(self):
        self.write(reply(165_000))
        self.assertIn("41 %", context_watch.context(self.event()))
        self.write(reply(179_999))
        self.assertIsNone(context_watch.context(self.event()))   # Just below the second threshold
        self.write(reply(180_000))
        text = context_watch.context(self.event())
        self.assertIn("45 %", text)
        self.assertIn("start no new work", text)

    def test_a_single_level_is_the_final_one_in_every_transition(self):
        with patch.dict(os.environ, {"AGENT_PACK_HANDOFF_AT": "45"}):
            for mode in ("manual", "new_session", "clear", "auto_clear"):
                for client in ("claude", "codex"):
                    if client == "codex" and mode == "manual":
                        continue  # silent by design
                    with self.subTest(mode=mode, client=client):
                        (self.dir / "config/agent-pack.json").write_text(json.dumps({"context": {"transition": mode}}))
                        text = context_watch.main_context(self.event(), client, f"{mode}-{client}", 180_000)
                        self.assertIn("start no new work", text)
                        self.assertNotIn("mid-task, go on", text.lower())

    def test_parallel_hooks_name_a_level_once(self):
        self.write(reply(180_000))
        real, together = context_watch.read_state, threading.Barrier(4)

        def slow(path):
            found = real(path)
            time.sleep(0.05)  # without a lock every hook has read the state before the first one writes it
            return found

        def hook():
            together.wait()
            return context_watch.context(self.event())
        with patch.object(context_watch, "read_state", slow), ThreadPoolExecutor(4) as pool:
            said = [found.result() for found in [pool.submit(hook) for _ in range(4)]]
        self.assertEqual(len([text for text in said if text]), 1, said)

    def test_a_lock_that_stays_taken_does_not_hold_the_hook(self):
        self.write(reply(180_000))
        path = context_watch.state_file(self.session)
        with context_watch.state_lock(path), patch.object(context_watch, "LOCK_WAIT", 0.05):
            self.assertIn("start no new work", context_watch.context(self.event()))

    def test_clear_mode_prepares_at_160k_and_arms_at_180k(self):
        config = self.dir / "config/agent-pack.json"
        config.write_text(json.dumps({"context": {"transition": "clear"}}))
        os.environ["AGENT_PACK_NEW_SESSION"] = "ap-launch --"
        self.write(reply(160_000))
        first = context_watch.context(self.event())
        self.assertIn("Prepare or update", first)
        self.assertNotIn("--arm", first)
        self.write(reply(180_000))
        second = context_watch.context(self.event())
        self.assertIn("start no new work", second)
        self.assertIn("clear_handoff.py --arm", second)
        self.assertNotIn("new_session.py", second)

    def test_transition_modes_unset_clear_new_session_auto_clear_manual(self):
        config = self.dir / "config/agent-pack.json"
        for written, shown, auto in ((None, "new_session", False), ("clear", "clear", False),
                                     ("new_session", "new_session", False), ("auto_clear", "clear", True),
                                     ("manual", "manual", False)):
            with self.subTest(transition=written):
                config.write_text(json.dumps({"context": {} if written is None else {"transition": written}}))
                self.assertEqual(context_watch.transition(self.dir), shown)
                self.assertIs(context_watch.auto_clear(self.dir), auto)
        config.write_text(json.dumps({"context": {"transition": "sideways"}}))
        self.assertEqual(context_watch.transition(self.dir), "manual")
        self.assertFalse(context_watch.auto_clear(self.dir))

    def test_auto_clear_second_mark_tells_the_agent_to_end_the_turn(self):
        config = self.dir / "config/agent-pack.json"
        texts = {}
        for mode in ("clear", "auto_clear"):
            config.write_text(json.dumps({"context": {"transition": mode}}))
            self.session = f"s-{mode}"
            self.write(reply(180_000))
            texts[mode] = context_watch.context(self.event())
            self.assertIn("clear_handoff.py --arm", texts[mode])
        self.assertIn("tell the user to run /clear and then send Continue", texts["clear"])
        self.assertNotIn("clears itself", texts["clear"])
        self.assertIn("clears itself when this turn ends", texts["auto_clear"])
        self.assertIn("refused", texts["auto_clear"])
        self.assertIn("If it says to run /clear, tell the user to run /clear and then send Continue", texts["auto_clear"])

    def test_other_clients_use_main_thresholds_and_keep_headless_run_out(self):
        (self.dir / "config/agent-pack.json").write_text(json.dumps({"context": {"transition": "clear"}}))

        def event(client, tokens):
            if client == "codex":
                rollout = self.codex_rollout(tokens, name=f"codex-{tokens}.jsonl")
                return self.event(transcript_path=rollout)
            if client == "antigravity":
                self.transcript.write_text(json.dumps({"input_tokens": tokens}))
                return {"conversationId": self.session, "rootConversationId": self.session,
                        "transcriptPath": str(self.transcript)}
            return {"session_id": self.session, "tokens": tokens}

        for client in ("codex", "antigravity", "opencode"):
            with self.subTest(client=client):
                self.assertIsNone(context_watch.context(event(client, 159_999), client))
                with patch.dict(os.environ, {"AGENT_PACK_CONTEXT_HEADLESS": "1"}):
                    self.assertIsNone(context_watch.context(event(client, 180_000), client))
                self.assertIn("Prepare or update", context_watch.context(event(client, 160_000), client))
                handoff = context_watch.context(event(client, 180_000), client)
                self.assertIn(f"--client {client} --session {self.session}", handoff)
                self.assertIsNone(context_watch.context(event(client, 180_000), client))

    def client_event(self, client, tokens):
        if client == "codex":
            rollout = self.codex_rollout(tokens, name=f"codex-{self.session}-{tokens}.jsonl")
            return self.event(transcript_path=rollout)
        if client == "antigravity":
            self.transcript.write_text(json.dumps({"input_tokens": tokens}))
            return {"conversationId": self.session, "rootConversationId": self.session,
                    "transcriptPath": str(self.transcript)}
        return {"session_id": self.session, "tokens": tokens}

    def test_other_clients_get_both_marks_with_new_session_and_no_launcher(self):
        config = self.dir / "config/agent-pack.json"
        os.environ["AGENT_PACK_NEW_SESSION"] = "ap-launch --"
        for written in ({"invocation": {"new_session": "auto"}},   # no transition: a project that never set it
                        {"invocation": {"new_session": "propose"}, "context": {"transition": "new_session"}}):
            config.write_text(json.dumps(written))
            for client in ("codex", "antigravity", "opencode"):
                with self.subTest(client=client, config=written):
                    self.session = f"s-{client}-{len(written)}"
                    say = lambda tokens, who=client: context_watch.context(self.client_event(who, tokens), who)
                    self.assertIsNone(say(159_999))
                    with patch.dict(os.environ, {"AGENT_PACK_CONTEXT_HEADLESS": "1"}):
                        self.assertIsNone(say(180_000))
                    first = say(160_000)
                    self.assertIn("If the current task is finished", first)
                    self.assertIn("mid-task, go on", first)
                    self.assertNotIn("start no new work", first)
                    self.assertIsNone(say(170_000))
                    second = say(180_000)
                    self.assertIn("start no new work", second)
                    self.assertIn("end the reply with the handoff's Resume text", second)
                    self.assertIsNone(say(200_000))
                    self.assertIsNone(say(100_000))   # below the first mark: the levels start over
                    both = say(250_000)               # both marks crossed at once: the second text
                    self.assertIn("start no new work", both)
                    self.assertIsNone(say(250_000))
                    self.assertIsNone(say(100_000))
                    self.assertIn("mid-task, go on", say(165_000))
                    for text in (first, second, both):
                        self.assertIn("scripts/sessions.py resume <handoff file>", text)
                        for forbidden in ("new_session", "/clear", "clear_handoff", "--confirmed"):
                            self.assertNotIn(forbidden, text)

    def test_other_clients_get_nothing_with_a_manual_or_invalid_transition(self):
        config = self.dir / "config/agent-pack.json"
        for written in ("manual", "sideways"):
            config.write_text(json.dumps({"context": {"transition": written}}))
            for client in ("codex", "antigravity", "opencode"):
                with self.subTest(client=client, transition=written):
                    self.assertIsNone(context_watch.context(self.client_event(client, 250_000), client))

    def test_fresh_root_continuation_dispatch(self):
        common = {"cwd": str(self.dir), "prompt": "Continue AP-123456abcdef"}
        for client, event in (
            ("codex", {**self.event(), **common, "hook_event_name": "UserPromptSubmit"}),
            ("opencode", {**common, "session_id": self.session, "hook_event_name": "UserPromptSubmit"}),
            ("antigravity", {"cwd": common["cwd"], "lastUserInput": common["prompt"], "invocationNum": 0,
                            "rootConversationId": self.session, "conversationId": self.session,
                            "transcriptPath": str(self.transcript)}),
        ):
            with self.subTest(client=client), patch("clear_handoff.claim_continuation", return_value="Resume") as claim:
                self.assertEqual(context_watch.context(event, client), "Resume")
                claim.assert_called_once_with(common["cwd"], client, self.session, common["prompt"])

    def test_a_jump_past_both_levels_asks_for_the_handoff_now(self):
        self.write(reply(250_000))
        text = context_watch.context(self.event())
        self.assertIn("write or update the session's handoff now", text)
        self.assertNotIn("/clear", text)

    def mode(self, mode):
        (self.dir / "config").mkdir(exist_ok=True)
        (self.dir / "config/agent-pack.json").write_text(json.dumps({"invocation": {"new_session": mode}}))

    def test_a_new_session_command_alone_is_manual(self):
        os.environ["AGENT_PACK_NEW_SESSION"] = "ap-launch --"
        self.write(reply(165_000))
        text = context_watch.context(self.event(cwd=str(self.dir)))
        self.assertNotIn("new_session.py", text)
        self.assertIn("/clear", text)

    def test_propose_asks_the_person_before_new_session_py(self):
        os.environ["AGENT_PACK_NEW_SESSION"] = "ap-launch --"
        self.mode("propose")
        self.write(reply(165_000))
        text = context_watch.context(self.event(cwd=str(self.dir)))
        self.assertIn("ask the person in one line", text)
        self.assertIn("scripts/new_session.py --handoff <file> --confirmed", text)
        self.write(reply(245_000))
        self.assertIn("--confirmed", context_watch.context(self.event(cwd=str(self.dir))))

    def test_a_failing_mode_lookup_still_gives_the_reminder(self):
        os.environ["AGENT_PACK_NEW_SESSION"] = "ap-launch --"
        self.mode("auto")
        self.write(reply(165_000))
        with patch("new_session.session_mode", side_effect=ImportError("boom")):
            text = context_watch.context(self.event(cwd=str(self.dir)))
        self.assertIn("/clear", text)
        self.assertNotIn("new_session.py", text)

    def test_auto_names_new_session_py_at_both_levels(self):
        self.mode("auto")
        self.write(reply(165_000))
        self.assertNotIn("new_session.py", context_watch.context(self.event(cwd=str(self.dir))))   # no launcher
        os.environ["AGENT_PACK_NEW_SESSION"] = "ap-launch --"
        self.session += "-relaunch"
        text = context_watch.context(self.event(cwd=str(self.dir)))
        self.assertIn("scripts/new_session.py --handoff", text)
        self.assertIn("nothing is in flight", text)
        self.assertNotIn("/clear", text)
        self.assertNotIn("--confirmed", text)
        self.write(reply(245_000))
        text = context_watch.context(self.event(cwd=str(self.dir)))
        self.assertIn("write or update the session's handoff now", text)
        self.assertIn("start no new work", text)
        self.assertIn("update that handoff again", text)
        self.assertIn("scripts/new_session.py --handoff", text)
        self.assertNotIn("Resume text.", text)

    def test_each_level_is_named_once(self):
        self.write(reply(165_000))
        first = context_watch.context(self.event())
        self.assertIn("If the current task is finished", first)
        self.assertIn("/clear", first)
        self.assertIn("41 %", first)
        self.assertIsNone(context_watch.context(self.event()))
        self.write(reply(310_000))
        second = context_watch.context(self.event())
        self.assertIn("write or update the session's handoff now", second)
        self.assertNotIn("/clear", second)
        # The second level stops new work and hands over once the running work ended (user decision 2026-12-11).
        self.assertIn("start no new work", second)
        self.assertIn("finish only the step in progress", second)
        self.assertIn("the next one starts from the handoff's Resume text", second)
        self.assertIsNone(context_watch.context(self.event()))

    def test_a_compaction_starts_the_levels_over(self):
        self.write(reply(210_000))
        self.assertIsNotNone(context_watch.context(self.event()))
        self.write(reply(40_000))
        self.assertIsNone(context_watch.context(self.event()))
        self.write(reply(165_000))
        self.assertIn("/clear", context_watch.context(self.event()))

    def test_synthetic_replies_do_not_start_the_levels_over(self):
        self.write(reply(210_000))
        self.assertIsNotNone(context_watch.context(self.event()))
        self.write({"type": "assistant", "isSidechain": False,
                    "message": {"model": "<synthetic>", "usage": {"input_tokens": 0, "output_tokens": 0}}})
        self.assertIsNone(context_watch.context(self.event()))
        self.write(reply(212_000))
        self.assertIsNone(context_watch.context(self.event()))

    def test_subagent_replies_in_the_main_transcript_are_ignored(self):
        self.write(reply(100_000), reply(390_000, sidechain=True))
        self.assertIsNone(context_watch.context(self.event()))

    def sub_write(self, *entries, agent="a1"):
        folder = self.dir / "session" / "subagents"
        folder.mkdir(parents=True, exist_ok=True)
        with (folder / f"agent-{agent}.jsonl").open("a") as stream:
            for entry in entries:
                stream.write(json.dumps(entry) + "\n")

    def test_subagent_is_told_to_wrap_up_at_the_threshold_once(self):
        self.write(reply(1_000))
        self.sub_write(reply(199_999, sidechain=True))
        self.assertIsNone(context_watch.context(self.event(agent_id="a1")))
        self.sub_write(reply(200_000, sidechain=True))
        text = context_watch.context(self.event(agent_id="a1"))
        self.assertIn("200,000 tokens", text)
        self.assertIn("STATUS: PARTIAL", text)
        self.assertIsNone(context_watch.context(self.event(agent_id="a1")))
        self.sub_write(reply(250_000, sidechain=True))
        self.assertIsNone(context_watch.context(self.event(agent_id="a1")))

    def test_subagent_event_leaves_the_main_state_alone(self):
        self.write(reply(165_000))
        self.sub_write(reply(210_000, sidechain=True))
        self.assertIn("STATUS: PARTIAL", context_watch.context(self.event(agent_id="a1")))
        self.assertIn("41 %", context_watch.context(self.event()))
        self.assertIsNone(context_watch.context(self.event()))
        self.sub_write(reply(210_000, sidechain=True), agent="a2")
        self.assertIn("STATUS: PARTIAL", context_watch.context(self.event(agent_id="a2")))

    def codex_rollout(self, *totals, name="rollout-sub.jsonl"):
        path = self.dir / name
        with path.open("a") as stream:
            stream.write(json.dumps({"type": "session_meta", "payload": {"id": "sub"}}) + "\n")
            for total in totals:
                usage = {"input_tokens": total - 10, "cached_input_tokens": total // 2, "output_tokens": 10,
                         "total_tokens": total}
                stream.write(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
                    "total_token_usage": {"total_tokens": total * 3}, "last_token_usage": usage}}}) + "\n")
        return str(path)

    def test_codex_subagent_reads_its_own_rollout_once(self):
        # Codex 0.177.3 (live test 2026-12-13): a subagent's PostToolUse has agent_id and its own rollout as
        # transcript_path; the context is last_token_usage.total_tokens, not the running total
        rollout = self.codex_rollout(120_000, 199_999)
        event = {"session_id": self.session, "transcript_path": rollout, "hook_event_name": "PostToolUse",
                 "agent_id": "c1", "agent_type": "default"}
        self.assertIsNone(context_watch.context(event, "codex"))
        self.codex_rollout(200_000)
        text = context_watch.context(event, "codex")
        self.assertIn("200,000 tokens", text)
        self.assertIn("STATUS: PARTIAL", text)
        self.assertIsNone(context_watch.context(event, "codex"))

    def test_codex_first_hook_reads_token_usage_record(self):
        # live test 2026-12-14: at a subagent's first PostToolUse the rollout has a token_usage_record but no
        # token_count yet (that one follows the tool output); the latest record of either kind wins
        def record(total):
            return json.dumps({"type": "token_usage_record", "payload": {
                "usage": {"input_tokens": total - 23, "output_tokens": 23, "total_tokens": total},
                "thread_token_usage": {"total_tokens": 900_000}}}) + "\n"
        first = self.dir / "rollout-first.jsonl"
        first.write_text(json.dumps({"type": "session_meta", "payload": {}}) + "\n" + record(205_023))
        event = {"session_id": self.session, "transcript_path": str(first), "hook_event_name": "PostToolUse",
                 "agent_id": "c6", "agent_type": "default"}
        self.assertIn("205,023 tokens", context_watch.context(event, "codex"))
        newer_count = Path(self.codex_rollout(1_000, name="rollout-mixed.jsonl"))
        newer_count.write_text(record(250_000) + newer_count.read_text())
        self.assertIsNone(context_watch.context({**event, "agent_id": "c7", "transcript_path": str(newer_count)},
                                                "codex"))

    def test_opencode_child_session_is_warned_on_every_call_past_the_threshold(self):
        # live test 2026-12-14 (OpenCode 2.5.1): a context-hook push lasts one model request, so no marker
        self.manual_transition()
        event = {"session_id": "ses_parent", "agent_id": "ses_child", "tokens": 199_999}
        self.assertIsNone(context_watch.context(event, "opencode"))
        for _ in range(2):
            self.assertIn("200,000 tokens", context_watch.context({**event, "tokens": 200_000}, "opencode"))
        for bad in ({**event, "tokens": True}, {**event, "tokens": "250000"}, {**event, "agent_id": ""},
                    {"session_id": "ses_parent", "tokens": 250_000}):
            self.assertIsNone(context_watch.context(bad, "opencode"))
        with patch.dict(context_watch.os.environ, {"AGENT_PACK_SUBAGENT_HANDOFF_AT": "1000"}):
            self.assertIn("STATUS: PARTIAL", context_watch.context({**event, "tokens": 1_000}, "opencode"))
        with patch.dict(context_watch.os.environ, {"AGENT_PACK_CONTEXT_WATCH": "0"}):
            self.assertIsNone(context_watch.context({**event, "tokens": 250_000}, "opencode"))
        with patch.object(context_watch.sys, "argv", ["context_watch.py", "--hook", "--client", "opencode"]), \
                patch.object(context_watch.sys, "stdin", io.StringIO(json.dumps({**event, "tokens": 250_000}))), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(context_watch.main(), 0)
        self.assertIn("250,000 tokens", json.loads(out.getvalue())["hookSpecificOutput"]["additionalContext"])

    def manual_transition(self):
        (self.dir / "config/agent-pack.json").write_text(json.dumps({"context": {"transition": "manual"}}))

    def test_codex_main_session_and_missing_usage_say_nothing(self):
        self.manual_transition()
        rollout = self.codex_rollout(390_000, name="rollout-main.jsonl")
        main = {"session_id": self.session, "transcript_path": rollout, "hook_event_name": "PostToolUse"}
        self.assertIsNone(context_watch.context(main, "codex"))
        empty = self.dir / "rollout-empty.jsonl"
        empty.write_text(json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": None}}) + "\n")
        self.assertIsNone(context_watch.context({**main, "agent_id": "c2", "transcript_path": str(empty)}, "codex"))
        broken = Path(self.codex_rollout(250_000, name="rollout-broken.jsonl"))
        with broken.open("a") as stream:  # malformed records after a valid one: skipped, not an error
            stream.write("42\n" + json.dumps({"type": "event_msg", "payload": {"type": "token_count", "info": {
                "last_token_usage": {"total_tokens": "many"}}}}) + "\n")
        self.assertIn("250,000 tokens", context_watch.context({**main, "agent_id": "c5", "transcript_path": str(broken)},
                                                              "codex"))
        self.assertIsNone(context_watch.context({**main, "agent_id": "c3",
                                                 "transcript_path": str(self.dir / "absent.jsonl")}, "codex"))

    def test_codex_hook_prints_codex_output(self):
        rollout = self.codex_rollout(250_000)
        event = {"session_id": self.session, "transcript_path": rollout, "hook_event_name": "PostToolUse",
                 "agent_id": "c4"}
        with patch.object(context_watch.sys, "argv", ["context_watch.py", "--hook", "--client", "codex"]), \
                patch.object(context_watch.sys, "stdin", io.StringIO(json.dumps(event))), \
                patch("sys.stdout", new_callable=io.StringIO) as out:
            self.assertEqual(context_watch.main(), 0)
        output = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "PostToolUse")
        self.assertIn("STATUS: PARTIAL", output["additionalContext"])

    def agy_transcript(self, *calls, name="transcript_full.jsonl"):
        """An agy 1.5 transcript: a system message, then per model call a PLANNER_RESPONSE with token counts."""
        path = self.dir / name
        with path.open("w") as stream:
            stream.write(json.dumps({"step_index": 0, "type": "SYSTEM_MESSAGE", "content": "task"}) + "\n")
            for index, (fresh, cached) in enumerate(calls, 1):
                stream.write(json.dumps({"step_index": index, "type": "PLANNER_RESPONSE", "input_tokens": fresh,
                                         "cache_read_tokens": cached, "output_tokens": 100}) + "\n")
                stream.write(json.dumps({"step_index": index, "type": "GENERIC", "content": "out"}) + "\n")
        return str(path)

    def test_antigravity_subagent_is_warned_once(self):
        # agy 1.5.30 (live test 2026-12-14): PreInvocation of a subagent carries its own conversationId and transcript,
        # and the root conversation's id; an injected systemMessage stays in the conversation, so once is enough
        event = {"conversationId": "sub", "rootConversationId": "root", "hookEventName": "PreInvocation",
                 "transcriptPath": self.agy_transcript((9_000, 0), (2_000, 197_799))}
        self.assertIsNone(context_watch.context(event, "antigravity"))
        self.agy_transcript((9_000, 0), (2_000, 197_900))
        text = context_watch.context(event, "antigravity")
        self.assertIn("200,000 tokens", text)
        self.assertIn("STATUS: PARTIAL", text)
        self.assertIsNone(context_watch.context(event, "antigravity"))
        other = {**event, "conversationId": "sub2"}  # another subagent of the same root has its own marker
        self.assertIn("200,000 tokens", context_watch.context(other, "antigravity"))

    def test_antigravity_main_conversation_and_missing_data_say_nothing(self):
        self.manual_transition()
        transcript = self.agy_transcript((2_000, 300_000))
        main = {"conversationId": "root", "rootConversationId": "root", "transcriptPath": transcript}
        self.assertIsNone(context_watch.context(main, "antigravity"))
        sub = {**main, "conversationId": "sub"}
        for bad in ({**sub, "rootConversationId": None}, {**sub, "conversationId": ""},
                    {**sub, "transcriptPath": str(self.dir / "absent.jsonl")}):  # no transcript before the first call
            self.assertIsNone(context_watch.context(bad, "antigravity"))
        broken = Path(self.agy_transcript((2_000, 300_000), name="broken.jsonl"))
        with broken.open("a") as stream:  # malformed records after a valid one: skipped, not an error
            stream.write("42\n" + json.dumps({"input_tokens": "many", "cache_read_tokens": 1}) + "\n")
        self.assertIn("302,100 tokens", context_watch.context({**sub, "conversationId": "s3",
                                                               "transcriptPath": str(broken)}, "antigravity"))
        empty = self.dir / "empty.jsonl"
        empty.write_text(json.dumps({"input_tokens": None, "cache_read_tokens": None, "output_tokens": None}) + "\n")
        self.assertIsNone(context_watch.context({**sub, "conversationId": "s4", "transcriptPath": str(empty)},
                                                "antigravity"))

    def test_antigravity_hook_prints_inject_steps_only(self):
        self.manual_transition()
        event = {"conversationId": "sub", "rootConversationId": "root2",
                 "transcriptPath": self.agy_transcript((2_000, 250_000))}
        for payload, injected in ((event, True), ({**event, "conversationId": "root2"}, False)):
            with patch.object(context_watch.sys, "argv", ["context_watch.py", "--hook", "--client", "antigravity"]), \
                    patch.object(context_watch.sys, "stdin", io.StringIO(json.dumps(payload))), \
                    patch("sys.stdout", new_callable=io.StringIO) as out:
                self.assertEqual(context_watch.main(), 0)
            output = json.loads(out.getvalue())
            if not injected:
                self.assertEqual(output, {})
                continue
            self.assertEqual(list(output), ["injectSteps"])  # agy parses the output strictly
            message = output["injectSteps"][0]["systemMessage"]
            self.assertEqual(list(message), ["systemMessage"])
            self.assertIn("252,100 tokens", message["systemMessage"])

    def test_subagent_marker_already_claimed_says_nothing(self):
        self.write(reply(1_000))
        self.sub_write(reply(210_000, sidechain=True))
        context_watch.state_file(self.session, "a1").touch()  # an overlapping hook created it first
        self.assertIsNone(context_watch.context(self.event(agent_id="a1")))

    def test_subagent_is_told_not_to_commit(self):
        self.write(reply(1_000))
        self.sub_write(reply(210_000, sidechain=True))
        text = context_watch.context(self.event(agent_id="a1"))
        self.assertIn("Do not commit", text)
        self.assertIn("final commit is already made, finish and report as usual", text)

    def test_subagent_without_transcript_or_usage_says_nothing(self):
        self.write(reply(390_000))
        self.assertIsNone(context_watch.context(self.event(agent_id="a1")))
        zero = {"type": "assistant", "isSidechain": True, "message": {"usage": {"input_tokens": 0, "output_tokens": 0}}}
        self.sub_write(zero)
        self.assertIsNone(context_watch.context(self.event(agent_id="a1")))

    def test_subagent_threshold_setting_and_switch(self):
        self.write(reply(1_000))
        self.sub_write(reply(60_000, sidechain=True))
        with patch.dict(os.environ, {"AGENT_PACK_SUBAGENT_HANDOFF_AT": "50000"}):
            self.assertIn("60,000 tokens", context_watch.context(self.event(agent_id="a1")))
        for bad in ("abc", "0", "-5"):  # each on a fresh agent: an invalid value gives the default, 200000
            agent = f"bad{bad}"
            with patch.dict(os.environ, {"AGENT_PACK_SUBAGENT_HANDOFF_AT": bad}):
                self.sub_write(reply(199_999, sidechain=True), agent=agent)
                self.assertIsNone(context_watch.context(self.event(agent_id=agent)), bad)
                self.sub_write(reply(200_000, sidechain=True), agent=agent)
                self.assertIn("200,000 tokens", context_watch.context(self.event(agent_id=agent)), bad)
        self.sub_write(reply(300_000, sidechain=True), agent="a4")
        with patch.dict(os.environ, {"AGENT_PACK_CONTEXT_WATCH": "0"}):
            self.assertIsNone(context_watch.context(self.event(agent_id="a4")))

    def test_settings_change_the_window_the_levels_and_turn_it_off(self):
        self.write(reply(120_000))
        with patch.dict(os.environ, {"AGENT_PACK_CONTEXT_WINDOW": "200000"}):
            self.assertIn("60 %", context_watch.context(self.event()))
        with patch.dict(os.environ, {"AGENT_PACK_HANDOFF_AT": "25", "AGENT_PACK_CONTEXT_WINDOW": "400000"}):
            self.session += "-b"
            self.assertIn("30 %", context_watch.context(self.event()))
        with patch.dict(os.environ, {"AGENT_PACK_CONTEXT_WATCH": "0"}):
            self.session += "-c"
            self.assertIsNone(context_watch.context(self.event()))

    def test_the_config_sets_the_limits_and_the_environment_overrides_it(self):
        names = ("AGENT_PACK_CONTEXT_WINDOW", "AGENT_PACK_HANDOFF_AT", "AGENT_PACK_SUBAGENT_HANDOFF_AT")
        clean = {key: value for key, value in os.environ.items() if key not in names}
        with tempfile.TemporaryDirectory() as folder, patch.object(context_watch, "ROOT", Path(folder)), \
                patch.dict(os.environ, clean, clear=True):
            read = lambda: (context_watch.window(), context_watch.levels(), context_watch.subagent_threshold())
            self.assertEqual(read(), (400_000, (40, 45), 200_000))  # no file
            (Path(folder) / "config").mkdir()
            config = Path(folder) / "config/agent-pack.json"
            config.write_text(json.dumps({"context": {"window_tokens": 300_000, "handoff_at_percent": [60, 30],
                                                      "subagent_handoff_at_tokens": 90_000}}))
            self.assertEqual(read(), (300_000, (30, 60), 90_000))
            with patch.dict(os.environ, dict(zip(names, ("400000", "25", "70000"), strict=True))):
                self.assertEqual(read(), (400_000, (25,), 70_000))
            with patch.dict(os.environ, dict(zip(names, ("x", "x", "0"), strict=True))):
                self.assertEqual(read(), (300_000, (30, 60), 90_000))
            for bad in ({"window_tokens": 0}, {"handoff_at_percent": "40"}, {"subagent_handoff_at_tokens": True}):
                config.write_text(json.dumps({"context": bad}))
                self.assertEqual(read(), (400_000, (40, 45), 200_000), bad)  # a hook never fails
                with self.assertRaises(ValueError):  # the sync does
                    context_watch.context_settings({"context": bad})

    def test_missing_or_broken_transcript_never_blocks(self):
        for stdin in ('{"session_id": "x", "transcript_path": "/nonexistent.jsonl"}', "not json", ""):
            with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", new_callable=io.StringIO) as out, \
                    patch("sys.argv", ["context_watch.py", "--hook"]):
                self.assertEqual(context_watch.main(), 0)
                self.assertEqual(json.loads(out.getvalue()), {})

    def test_hook_output_names_the_event(self):
        self.write(reply(250_000))
        stdin = json.dumps(self.event(hook_event_name="UserPromptSubmit"))
        with patch("sys.stdin", io.StringIO(stdin)), patch("sys.stdout", new_callable=io.StringIO) as out, \
                patch("sys.argv", ["context_watch.py", "--hook"]):
            context_watch.main()
        output = json.loads(out.getvalue())["hookSpecificOutput"]
        self.assertEqual(output["hookEventName"], "UserPromptSubmit")
        self.assertIn("/ap-handoff", output["additionalContext"])


if __name__ == "__main__":
    unittest.main()
