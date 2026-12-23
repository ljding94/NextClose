"""Unit tests for quant scoring engine: Hit Rate, Brier, BSS, VOID days, streaks, baselines."""

from __future__ import annotations

import unittest

from arena.prompt import prediction_to_p_up
from arena.scoring import (
    compute_brier_score,
    compute_brier_skill_score,
    compute_streak,
    determine_outcome,
    score_arena,
    settle_prediction_record,
)

SLOTS = [
    {"slot": "gemini", "display_name": "Gemini", "model_id": "google/gemini-2.5-pro", "color": "#4285F4"},
    {"slot": "gpt", "display_name": "GPT", "model_id": "openai/gpt-4.1", "color": "#10A37F"},
    {"slot": "grok", "display_name": "Grok", "model_id": "x-ai/grok-3", "color": "#F59E0B"},
    {"slot": "claude", "display_name": "Claude", "model_id": "anthropic/claude-sonnet-4", "color": "#D97757"},
]


def _make_record(
    day_number: int,
    as_of_date: str,
    target_date: str,
    prev_close: float,
    today_pct: float,
    calls: dict[str, tuple[str, int]],
) -> dict:
    preds = {}
    for slot_cfg in SLOTS:
        sid = slot_cfg["slot"]
        direction, conf = calls[sid]
        preds[sid] = {
            "model_id": slot_cfg["model_id"],
            "display_name": slot_cfg["display_name"],
            "direction": direction,
            "confidence": conf,
            "p_up": prediction_to_p_up(direction, conf),
            "reason": "Test reason.",
        }
    return {
        "day_number": day_number,
        "as_of_date": as_of_date,
        "target_date": target_date,
        "packet_sha256": f"sha-{day_number}",
        "as_of_spy_close": prev_close,
        "as_of_spy_pct_change": today_pct,
        "predictions": preds,
        "settlement": {"status": "PENDING"},
    }


class TestScoringMath(unittest.TestCase):
    def test_prediction_to_p_up_mapping(self) -> None:
        self.assertAlmostEqual(prediction_to_p_up("UP", 50), 0.50)
        self.assertAlmostEqual(prediction_to_p_up("UP", 62), 0.62)
        self.assertAlmostEqual(prediction_to_p_up("UP", 100), 1.00)
        self.assertAlmostEqual(prediction_to_p_up("DOWN", 50), 0.50)
        self.assertAlmostEqual(prediction_to_p_up("DOWN", 58), 0.42)
        self.assertAlmostEqual(prediction_to_p_up("DOWN", 100), 0.00)

    def test_determine_outcome_up_down_void(self) -> None:
        direction, pct = determine_outcome(500.0, 502.5)
        self.assertEqual(direction, "UP")
        self.assertAlmostEqual(pct, 0.5)

        direction, pct = determine_outcome(500.0, 495.0)
        self.assertEqual(direction, "DOWN")
        self.assertAlmostEqual(pct, -1.0)

        direction, pct = determine_outcome(500.0, 500.0)
        self.assertEqual(direction, "VOID")
        self.assertEqual(pct, 0.0)

    def test_brier_and_bss_exact_values(self) -> None:
        # Outcomes: [1, 0, 1, 0] -> p_bar = 0.5, BS_ref = 0.25
        # Predictions: [0.8, 0.2, 0.7, 0.3]
        # Squared errors: [0.04, 0.04, 0.09, 0.09] -> mean = 0.065
        # BSS = 1 - 0.065 / 0.25 = 0.74
        p_ups = [0.8, 0.2, 0.7, 0.3]
        outcomes = [1.0, 0.0, 1.0, 0.0]
        bs = compute_brier_score(p_ups, outcomes)
        bss = compute_brier_skill_score(bs, outcomes)
        self.assertAlmostEqual(bs, 0.065, places=6)
        self.assertAlmostEqual(bss, 0.74, places=6)

    def test_bss_zero_variance_returns_none(self) -> None:
        # All outcomes identical -> p_bar * (1 - p_bar) == 0 -> BSS is None
        bs = compute_brier_score([0.7, 0.8], [1.0, 1.0])
        self.assertIsNotNone(bs)
        self.assertIsNone(compute_brier_skill_score(bs, [1.0, 1.0]))
        self.assertIsNone(compute_brier_skill_score(bs, [0.0, 0.0]))

    def test_streak_calculation(self) -> None:
        self.assertEqual(compute_streak([]), (0, "—"))
        self.assertEqual(compute_streak([True, False, True, True, True]), (3, "W3"))
        self.assertEqual(compute_streak([True, False, False]), (-2, "L2"))

    def test_void_day_excluded_from_denominators_and_streaks_plus_baselines(self) -> None:
        # Day 1: prev=100, today_pct=+0.5 -> settles at 102 (UP, y=1)
        r1 = settle_prediction_record(
            _make_record(
                1, "2026-01-05", "2026-01-06", 100.0, 0.5,
                {"gemini": ("UP", 70), "gpt": ("DOWN", 60), "grok": ("UP", 80), "claude": ("DOWN", 55)},
            ),
            actual_close=102.0,
            settled_at_utc="2026-01-06T21:00:00Z",
        )
        # Day 2: prev=102, today_pct=+2.0 -> settles at 102.0 (exact 0.00% -> VOID)
        r2 = settle_prediction_record(
            _make_record(
                2, "2026-01-06", "2026-01-07", 102.0, 2.0,
                {"gemini": ("DOWN", 90), "gpt": ("UP", 90), "grok": ("DOWN", 90), "claude": ("UP", 90)},
            ),
            actual_close=102.0,
            settled_at_utc="2026-01-07T21:00:00Z",
        )
        # Day 3: prev=102, today_pct=0.0 -> settles at 100.0 (DOWN, y=0)
        # Note: momentum baseline has today_pct=0.0 so Day 3 is excluded from momentum denominator!
        r3 = settle_prediction_record(
            _make_record(
                3, "2026-01-07", "2026-01-08", 102.0, 0.0,
                {"gemini": ("DOWN", 60), "gpt": ("DOWN", 70), "grok": ("UP", 60), "claude": ("DOWN", 80)},
            ),
            actual_close=100.0,
            settled_at_utc="2026-01-08T21:00:00Z",
        )
        # Day 4: PENDING
        r4 = _make_record(
            4, "2026-01-08", "2026-01-09", 100.0, -1.96,
            {"gemini": ("UP", 55), "gpt": ("UP", 55), "grok": ("DOWN", 65), "claude": ("UP", 60)},
        )

        self.assertEqual(r2["settlement"]["status"], "VOID")
        self.assertEqual(r2["settlement"]["actual_direction"], "VOID")
        self.assertIsNone(r2["settlement"]["results"]["gemini"]["brier"])

        scored = score_arena([r1, r2, r3, r4], SLOTS)
        summary = scored["summary"]
        self.assertEqual(summary["total_days"], 4)
        self.assertEqual(summary["settled_days"], 2)
        self.assertEqual(summary["void_days"], 1)
        self.assertEqual(summary["pending_days"], 1)
        self.assertAlmostEqual(summary["base_rate_up"], 0.5)
        self.assertAlmostEqual(summary["climatology_brier"], 0.25)

        models_by_id = {m["id"]: m for m in scored["models"]}

        # Gemini won Day 1 (UP 70 -> p_up=0.7, y=1 -> err^2=0.09) and Day 3 (DOWN 60 -> p_up=0.4, y=0 -> err^2=0.16)
        # VOID Day 2 must NOT break Gemini's W2 streak or enter denominator!
        gem = models_by_id["gemini"]
        self.assertEqual(gem["wins"], 2)
        self.assertEqual(gem["losses"], 0)
        self.assertEqual(gem["voids"], 1)
        self.assertEqual(gem["settled"], 2)
        self.assertAlmostEqual(gem["hit_rate"], 1.0)
        self.assertAlmostEqual(gem["brier_score"], 0.125, places=6)
        self.assertAlmostEqual(gem["brier_skill_score"], 0.5, places=6)
        self.assertEqual(gem["streak"], 2)
        self.assertEqual(gem["streak_label"], "W2")

        # Baselines
        baselines = {b["id"]: b for b in scored["baselines"]}

        # Always Up: Day 1 UP (win, err^2=0), Day 3 DOWN (loss, err^2=1) -> 1-1, hit=0.5, brier=0.5, BSS=-1.0
        au = baselines["always_up"]
        self.assertEqual(au["wins"], 1)
        self.assertEqual(au["losses"], 1)
        self.assertEqual(au["voids"], 1)
        self.assertAlmostEqual(au["hit_rate"], 0.5)
        self.assertAlmostEqual(au["brier_score"], 0.5)
        self.assertAlmostEqual(au["brier_skill_score"], -1.0)

        # Same as Today: Day 1 today_pct=+0.5 -> UP (win); Day 3 today_pct=0.0 -> excluded (voided)
        mom = baselines["same_as_today"]
        self.assertEqual(mom["wins"], 1)
        self.assertEqual(mom["losses"], 0)
        self.assertEqual(mom["settled"], 1)
        self.assertEqual(mom["voids"], 2)  # Day 2 VOID + Day 3 flat prior day

        # Coin Flip: exact Brier 0.25, hit_rate 0.5, BSS 0.0 when base rate is 0.5
        cf = baselines["coin_flip"]
        self.assertAlmostEqual(cf["brier_score"], 0.25)
        self.assertAlmostEqual(cf["hit_rate"], 0.5)
        self.assertAlmostEqual(cf["brier_skill_score"], 0.0)


if __name__ == "__main__":
    unittest.main()
