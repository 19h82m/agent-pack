"""The statusline shows context use against the handoff marks and the prompt-cache state, and never crashes."""
import io
import os
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

import statusline

GREEN, YELLOW, RED = statusline.GREEN, statusline.YELLOW, statusline.RED
FULL = {"context_window": {"used_percentage": 37.4, "context_window_size": 200000},
        "prompt_cache": {"warm": True, "ttl": "1h", "expires_at": 1000 + 42 * 60 + 30, "hit_ratio": 0.91}}


def ctx(percent):
    return {"context_window": {"used_percentage": percent}}


class StatuslineTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ["AGENT_PACK_HANDOFF_AT"] = "40,45"

    def test_full_input(self):
        self.assertEqual(statusline.render(FULL, now=1000),
                         f"{GREEN}ctx 37% (handoff 40){statusline.RESET} · cache 1h warm, 42m left · hit 91%")

    def test_without_prompt_cache(self):
        line = statusline.render(ctx(10))
        self.assertNotIn("cache", line)
        self.assertIn("ctx 10%", line)

    def test_missing_context_window(self):
        self.assertEqual(statusline.render({"prompt_cache": {"warm": False, "ttl": "5m"}}), "ctx ? · cache 5m cold")
        self.assertEqual(statusline.render({}), "ctx ?")
        self.assertEqual(statusline.render({"context_window": {"used_percentage": None}}), "ctx ?")

    def test_color_bands(self):
        for percent, color in ((0, GREEN), (39.9, GREEN), (40, YELLOW), (44, YELLOW), (45, RED), (90, RED)):
            self.assertTrue(statusline.render(ctx(percent)).startswith(color), percent)

    def test_shown_number_agrees_with_band(self):
        reset = statusline.RESET
        for percent, color, shown in ((39.9, GREEN, 39), (40, YELLOW, 40), (44.9, YELLOW, 44), (45, RED, 45)):
            self.assertEqual(statusline.render(ctx(percent)), f"{color}ctx {shown}% (handoff 40){reset}", percent)

    def test_env_override(self):
        os.environ["AGENT_PACK_HANDOFF_AT"] = "20,30"
        self.assertTrue(statusline.render(ctx(25)).startswith(YELLOW))
        self.assertIn("(handoff 20)", statusline.render(ctx(25)))
        self.assertTrue(statusline.render(ctx(30)).startswith(RED))

    def test_odd_cache_values(self):
        line = statusline.render({"prompt_cache": {"warm": True, "expires_at": 5, "hit_ratio": None}}, now=100)
        self.assertEqual(line, "ctx ? · cache warm, 0m left")

    def run_main(self, text):
        out = io.StringIO()
        with patch("sys.stdin", io.StringIO(text)), redirect_stdout(out):
            code = statusline.main()
        return code, out.getvalue()

    def test_bad_stdin_exits_zero(self):
        for text in ("", "not json", "[1, 2]", "null", '{"context_window": 5, "prompt_cache": "x"}'):
            code, out = self.run_main(text)
            self.assertEqual(code, 0, text)
            self.assertTrue(out.startswith("ctx ?"), text)


if __name__ == "__main__":
    unittest.main()
