from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from autodesign.agents.critic_agent import CriticAgent
from autodesign.llm_backend import TurnResponse


class _TextOnlyBackend:
    name = "fake"
    model = "fake-model"

    def __init__(self, stop_reason: str | None) -> None:
        self.stop_reason = stop_reason
        self.calls = 0

    def create_turn(self, **_kwargs):
        self.calls += 1
        return TurnResponse(text="I think the poster is fine.", stop_reason=self.stop_reason)

    def append_assistant(self, messages, resp) -> None:
        messages.append({"role": "assistant", "content": resp.text})

    def append_tool_results(self, messages, results) -> None:  # pragma: no cover
        raise AssertionError("no tool calls were made")


def _critic(backend: _TextOnlyBackend) -> CriticAgent:
    critic = CriticAgent.__new__(CriticAgent)
    critic.backend = backend
    critic.settings = SimpleNamespace(
        critic_max_turns=10,
        max_critique_iters=1,
        critic_max_images_per_turn=1,
        critic_thinking_budget=0,
    )
    critic.artifact_type = SimpleNamespace(value="poster")
    critic._system = lambda: "system"
    return critic


class CriticTextOnlyStopTests(unittest.TestCase):
    def test_turn_without_tool_calls_stops_and_reports_the_stop_reason(self) -> None:
        for stop_reason in ("max_tokens", "refusal", "other", "end_turn"):
            with self.subTest(stop_reason=stop_reason):
                backend = _TextOnlyBackend(stop_reason)
                with patch("autodesign.agents.critic_agent._index_renders", return_value={}), patch(
                    "autodesign.agents.critic_agent._build_user_text", return_value="review"
                ):
                    report = _critic(backend).critique(SimpleNamespace(), [], [], None)

                self.assertEqual(backend.calls, 1)
                self.assertEqual(report.verdict, "fail")
                self.assertEqual(report.score, 0.0)
                self.assertIn(f"stop_reason={stop_reason}", report.summary)


if __name__ == "__main__":
    unittest.main()
