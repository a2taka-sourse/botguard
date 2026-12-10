// Package guard implements pure, deterministic policy & verification logic
// for BotGuard: an on-chain strategy gate, circuit breaker, and tombstone ledger.
//
// Research foundations:
// - Pre-registered comparator commitment (arXiv:2608.01494)
// - Anytime-valid e-process & in-loop deflation for autonomous strategy discovery
//   (arXiv:2610.09339, arXiv:2611.14539)
// - Least-privilege bot execution & circuit breaker (arXiv:2608.24069)
package guard

import "errors"

type Status string

const (
	StatusPreRegistered Status = "PRE_REGISTERED"
	StatusVerified      Status = "VERIFIED"
	StatusLive          Status = "LIVE"
	StatusHalted        Status = "HALTED"
	StatusTombstoned    Status = "TOMBSTONED"
)

// VerificationReport stores deterministic off-chain Bot Linter metrics.
// Fixed-point integers (basis points = 1/10000) keep all checks deterministic in Gno.
type VerificationReport struct {
	DigestSHA256       string
	TrialsCount        int   // N trials audited in autonomous discovery loop
	EValueBps          int   // Sequential e-value * 10000 (e.g. 200000 = e-value 20.0)
	PlaceboDiffBps     int   // Conditional return minus any-day baseline (bps)
	ConditionalEdgeBps int   // Fill-conditioned net edge after fees & adverse selection (bps)
	DateShiftPassed    bool  // False-signal date-shift self-test passed
	ParamInvertPassed  bool  // Parameter inversion & outlier stress test passed
}

// Policy defines least-privilege limits for a live trading bot executor.
type Policy struct {
	MaxNotionalPerTrade int64
	MaxDailyLoss        int64
	AllowedVenue        string
}

type Strategy struct {
	ID              string
	Name            string
	ComparatorHash  string // Pre-registered baseline/comparator commitment
	Status          Status
	Policy          Policy
	Report          VerificationReport
	DailyPnL        int64
	TombstoneReason string
}

// RequiredEValueBps computes an anytime-valid e-value threshold with simple
// in-loop deflation for multiple testing: base 20.0 (alpha=0.05) scaled by trials.
// Returns e-value * 10000.
func RequiredEValueBps(trials int) int {
	if trials < 1 {
		trials = 1
	}
	// Base threshold e >= 20 (200,000 bps), inflated linearly for N trials (Bonferroni-style e-BH safety)
	return 200000 * trials
}

// EvaluateVerification checks whether an off-chain Bot Linter report satisfies
// all structural safety gates before promotion to LIVE.
func EvaluateVerification(r VerificationReport) (bool, string) {
	if r.DigestSHA256 == "" {
		return false, "missing_digest"
	}
	if !r.DateShiftPassed {
		return false, "failed_date_shift_self_check"
	}
	if !r.ParamInvertPassed {
		return false, "failed_param_inversion_sanity_check"
	}
	if r.PlaceboDiffBps <= 0 {
		return false, "no_edge_over_placebo_baseline"
	}
	if r.ConditionalEdgeBps <= 0 {
		return false, "negative_fill_conditioned_edge"
	}
	req := RequiredEValueBps(r.TrialsCount)
	if r.EValueBps < req {
		return false, "insufficient_deflated_e_value"
	}
	return true, "ok"
}

// CheckExecution enforces least-privilege execution limits and circuit breakers.
func CheckExecution(s *Strategy, venue string, notional int64, realizedDeltaPnL int64) error {
	if s.Status != StatusLive {
		return errors.New("strategy is not LIVE")
	}
	if venue != s.Policy.AllowedVenue {
		return errors.New("venue not in allowlist")
	}
	if notional <= 0 || notional > s.Policy.MaxNotionalPerTrade {
		return errors.New("notional exceeds per-trade cap")
	}
	s.DailyPnL += realizedDeltaPnL
	if s.Policy.MaxDailyLoss > 0 && -s.DailyPnL >= s.Policy.MaxDailyLoss {
		s.Status = StatusHalted
		return errors.New("circuit breaker triggered: daily loss limit reached")
	}
	return nil
}
