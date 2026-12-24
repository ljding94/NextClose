"""Unit tests for NextClose continuous scoring engine: Gaussian CRPS, CRPSS, coverage, baselines."""

from __future__ import annotations

import math
import unittest

from arena.prompt import derive_directional_fields, normal_cdf
from arena.scoring import (
    SIGMA_FLOOR_PCT,
    baseline_forecasts_for_record,
    compute_close_to_close_pct,
    compute_crpss,
    evaluate_single_forecast,
    gaussian_crps,
    score_arena,
    settle_prediction_record,
)

SLOTS = [
    {"slot": "gemini", "display_name": "Gemini", "model_id": "google/gemini-helium", "color": "#4285F4"},
    {"slot": "gpt", "display_name": "GPT", "model_id": "openai/gpt-6.2-sol", "color": "#10A37F"},
    {"slot": "grok", "display_name": "Grok", "model_id": "x-ai/grok-4.7", "color": "#F59E0B"},
    {"slot": "claude", "display_name": "Claude", "model_id": "anthropic/claude-sonnet-5.6", "color": "#D97757"},
]


def _make_record(
    day_number: int,
    trade_date: str,
    prior_close: float,
    prior_pct: float,
    premarket_pct: float,
    vol_20d: float,
    calls: dict[str, tuple[float, float]],
) -> dict:
    preds = {}
    for s_cfg in SLOTS:
        sid = s_cfg["slot"]
        mu, sigma = calls[sid]
        p_up, direction = derive_directional_fields(mu, sigma)
        preds[sid] = {
            "model_id": s_cfg["model_id"],
            "display_name": s_cfg["display_name"],
            "mu_pct": mu,
            "sigma_pct": sigma,
            "implied_p_up": p_up,
            "implied_direction": direction,
            "reason": "Test continuous forecast.",
        }
    return {
        "day_number": day_number,
        "trade_date": trade_date,
        "prior_close_date": "2026-01-02",
        "cutoff_et": f"{trade_date} 09:10 ET",
        "cutoff_utc": f"{trade_date}T14:10:00Z",
        "packet_sha256": f"sha-{day_number}",
        "prior_spy_close": prior_close,
        "prior_spy_pct_change": prior_pct,
        "premarket_pct": premarket_pct,
        "premarket_source": "mock:SPY_prepost",
        "realized_vol_20d_pct": vol_20d,
        "predictions": preds,
        "settlement": {"status": "PENDING"},
    }


class TestContinuousScoring(unittest.TestCase):
    def test_normal_cdf_and_derived_direction(self) -> None:
        self.assertAlmostEqual(normal_cdf(0.0), 0.5, places=6)
        self.assertAlmostEqual(normal_cdf(1.0), 0.841345, places=5)
        self.assertAlmostEqual(normal_cdf(-1.0), 0.158655, places=5)

        p_up, d = derive_directional_fields(0.80, 0.80)
        self.assertAlmostEqual(p_up, 0.841345, places=5)
        self.assertEqual(d, "UP")

        p_up, d = derive_directional_fields(-0.50, 0.50)
        self.assertAlmostEqual(p_up, 0.158655, places=5)
        self.assertEqual(d, "DOWN")

        p_up, d = derive_directional_fields(0.0, 0.75)
        self.assertAlmostEqual(p_up, 0.5, places=6)
        self.assertEqual(d, "FLAT")

    def test_gaussian_crps_exact_at_center_and_symmetry(self) -> None:
        # At y == mu: CRPS = sigma * (sqrt(2) - 1) / sqrt(pi)
        sigma = 0.85
        expected = sigma * (math.sqrt(2.0) - 1.0) / math.sqrt(math.pi)
        self.assertAlmostEqual(gaussian_crps(0.4, sigma, 0.4), expected, places=10)

        # Symmetry around mu
        c_pos = gaussian_crps(0.3, 0.7, 1.1)
        c_neg = gaussian_crps(0.3, 0.7, -0.5)
        self.assertAlmostEqual(c_pos, c_neg, places=10)

    def test_gaussian_crps_converges_to_abs_error_as_sigma_approaches_zero(self) -> None:
        for mu, y in [(0.5, 1.75), (0.5, -0.80), (-0.25, -0.25), (0.0, 2.34)]:
            crps = gaussian_crps(mu, 1e-6, y)
            self.assertAlmostEqual(crps, abs(y - mu), places=5)

    def test_gaussian_crps_rejects_nonpositive_sigma(self) -> None:
        with self.assertRaises(ValueError):
            gaussian_crps(0.2, 0.0, 0.3)
        with self.assertRaises(ValueError):
            gaussian_crps(0.2, -0.5, 0.3)

    def test_evaluate_single_forecast_coverage_and_flat_exclusions(self) -> None:
        # Inside +/-1 sigma
        ev_in = evaluate_single_forecast(0.50, 0.60, 1.10)
        self.assertTrue(ev_in["in_1sigma"])
        self.assertAlmostEqual(ev_in["abs_error_pct"], 0.60)
        self.assertTrue(ev_in["directional_correct"])
        self.assertEqual(ev_in["directional_outcome"], "HIT")

        # Outside +/-1 sigma
        ev_out = evaluate_single_forecast(0.50, 0.60, 1.15)
        self.assertFalse(ev_out["in_1sigma"])

        # Exact 0.00% actual -> excluded from directional hit rate (still scored by CRPS!)
        ev_flat_actual = evaluate_single_forecast(0.50, 0.60, 0.0)
        self.assertIsNone(ev_flat_actual["directional_correct"])
        self.assertEqual(ev_flat_actual["directional_outcome"], "EXCLUDED")
        self.assertGreater(ev_flat_actual["crps"], 0.0)

        # mu == 0.0 -> excluded from directional hit rate
        ev_flat_mu = evaluate_single_forecast(0.0, 0.60, 0.80)
        self.assertIsNone(ev_flat_mu["directional_correct"])
        self.assertEqual(ev_flat_mu["directional_outcome"], "EXCLUDED")

    def test_premarket_flat_baseline_vix_primary_and_trailing_vol_fallback(self) -> None:
        # Primary: uses vix_1d_implied_pct when present for all 3 baselines
        rec_vix = _make_record(
            1, "2026-01-05", 600.0, -0.45, 0.32, 1.32,
            {"gemini": (0.3, 0.6), "gpt": (0.2, 0.5), "grok": (-0.1, 0.7), "claude": (0.1, 0.6)},
        )
        rec_vix["vix_1d_implied_pct"] = 0.9877
        b_vix = baseline_forecasts_for_record(rec_vix)
        for bid in ("premarket_flat", "always_up", "same_as_yesterday"):
            self.assertAlmostEqual(b_vix[bid]["sigma_pct"], 0.9877, places=4)
            self.assertEqual(b_vix[bid]["sigma_source"], "vix_1d_implied")
        self.assertEqual(b_vix["premarket_flat"]["mu_pct"], 0.32)
        self.assertEqual(b_vix["always_up"]["mu_pct"], 0.04)
        self.assertEqual(b_vix["same_as_yesterday"]["mu_pct"], -0.45)

        # Fallback: when VIX is missing, falls back to trailing_20d_vol_pct (floored at 0.20%)
        rec_fallback = _make_record(
            1, "2026-01-05", 600.0, -0.45, 0.32, 0.05,
            {"gemini": (0.3, 0.6), "gpt": (0.2, 0.5), "grok": (-0.1, 0.7), "claude": (0.1, 0.6)},
        )
        b_fb = baseline_forecasts_for_record(rec_fallback)
        self.assertEqual(b_fb["premarket_flat"]["sigma_pct"], SIGMA_FLOOR_PCT)
        self.assertEqual(b_fb["premarket_flat"]["sigma_source"], "trailing_20d_vol")

    def test_score_arena_crpss_coverage_and_ranking(self) -> None:
        # Day 1: prior=100, actual=101.0 (+1.00%), premarket=+0.20%, vol=0.80%
        r1 = settle_prediction_record(
            _make_record(
                1, "2026-01-05", 100.0, 0.50, 0.20, 0.80,
                {
                    "gemini": (0.95, 0.50),   # Spot-on, in 1-sigma, UP hit
                    "gpt": (0.20, 0.80),      # Same as premarket_flat -> exact same CRPS!
                    "grok": (-0.50, 0.60),    # Wrong direction, outside 1-sigma
                    "claude": (0.00, 0.70),   # Flat mu -> excluded from directional hit rate
                },
            ),
            actual_close=101.0,
            settled_at_utc="2026-01-05T21:15:00Z",
        )
        # Day 2: prior=101, actual=101.0 (0.00% flat actual), premarket=+0.40%, vol=0.80%
        r2 = settle_prediction_record(
            _make_record(
                2, "2026-01-06", 101.0, 1.00, 0.40, 0.80,
                {
                    "gemini": (0.05, 0.40),   # Spot-on, in 1-sigma
                    "gpt": (0.40, 0.80),      # Matches premarket_flat
                    "grok": (0.90, 0.50),     # Outside 1-sigma
                    "claude": (-0.10, 0.60),  # In 1-sigma
                },
            ),
            actual_close=101.0,
            settled_at_utc="2026-01-06T21:15:00Z",
        )
        self.assertAlmostEqual(compute_close_to_close_pct(100.0, 101.0), 1.0)
        scored = score_arena([r1, r2], SLOTS)
        self.assertEqual(scored["summary"]["settled_days"], 2)
        self.assertEqual(scored["summary"]["flat_actual_days"], 1)

        models_by_id = {m["id"]: m for m in scored["models"]}
        baselines_by_id = {b["id"]: b for b in scored["baselines"]}

        # Gemini must rank #1 with positive CRPSS and 100% +/-1-sigma coverage
        self.assertEqual(scored["models"][0]["id"], "gemini")
        self.assertGreater(models_by_id["gemini"]["crpss"], 0.0)
        self.assertAlmostEqual(models_by_id["gemini"]["coverage_1sigma"], 1.0)
        self.assertEqual(models_by_id["gemini"]["dir_wins"], 1)
        self.assertEqual(models_by_id["gemini"]["dir_excluded"], 1)

        # GPT matched premarket_flat exactly on both days -> CRPSS == 0.0
        self.assertAlmostEqual(
            models_by_id["gpt"]["mean_crps"],
            baselines_by_id["premarket_flat"]["mean_crps"],
            places=6,
        )
        self.assertAlmostEqual(models_by_id["gpt"]["crpss"], 0.0, places=6)
        self.assertAlmostEqual(baselines_by_id["premarket_flat"]["crpss"], 0.0, places=6)

        # Claude had mu=0 on Day 1 and actual=0 on Day 2 -> directional_hit_rate is None (2 excluded)
        self.assertEqual(models_by_id["claude"]["dir_excluded"], 2)
        self.assertIsNone(models_by_id["claude"]["directional_hit_rate"])

        # Direct compute_crpss sanity
        self.assertAlmostEqual(compute_crpss(0.30, 0.40), 0.25, places=6)


if __name__ == "__main__":
    unittest.main()
