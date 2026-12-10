package guard

import "testing"

func TestEvaluateVerificationPasses(t *testing.T) {
	r := VerificationReport{
		DigestSHA256:       "a1b2c3d4",
		TrialsCount:        3,
		EValueBps:          650000, // 65.0 >= 20.0 * 3
		PlaceboDiffBps:     42,
		ConditionalEdgeBps: 18,
		DateShiftPassed:    true,
		ParamInvertPassed:  true,
	}
	ok, reason := EvaluateVerification(r)
	if !ok || reason != "ok" {
		t.Fatalf("expected pass, got ok=%v reason=%s", ok, reason)
	}
}

func TestEvaluateVerificationRejectsUncontrolledMultiTesting(t *testing.T) {
	r := VerificationReport{
		DigestSHA256:       "deadbeef",
		TrialsCount:        10,
		EValueBps:          500000, // 50.0 < 20.0 * 10
		PlaceboDiffBps:     25,
		ConditionalEdgeBps: 10,
		DateShiftPassed:    true,
		ParamInvertPassed:  true,
	}
	ok, reason := EvaluateVerification(r)
	if ok || reason != "insufficient_deflated_e_value" {
		t.Fatalf("expected deflated e-value rejection, got ok=%v reason=%s", ok, reason)
	}
}

func TestCircuitBreakerHaltsStrategy(t *testing.T) {
	s := &Strategy{
		ID:     "strat-01",
		Status: StatusLive,
		Policy: Policy{
			MaxNotionalPerTrade: 10000,
			MaxDailyLoss:        3000,
			AllowedVenue:        "gmo_coin",
		},
	}
	if err := CheckExecution(s, "gmo_coin", 5000, -1000); err != nil {
		t.Fatalf("unexpected error: %v", err)
	}
	if err := CheckExecution(s, "gmo_coin", 5000, -2500); err == nil {
		t.Fatalf("expected circuit breaker error")
	}
	if s.Status != StatusHalted {
		t.Fatalf("expected HALTED status, got %s", s.Status)
	}
}
