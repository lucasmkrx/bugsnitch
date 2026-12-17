// SPDX-License-Identifier: MPL-2.0
package runner

import (
	"context"
	"errors"
	"strings"
	"testing"

	"github.com/lucasmkrx/bugsnitch/internal/agent"
	"github.com/lucasmkrx/bugsnitch/internal/protocol"
)

func TestSignoffRechecksRetainedEvidence(t *testing.T) {
	dir, issue := fixture(t)
	modelTurn = func(_ context.Context, a *Attempt, _, _ string, _ any) (agent.Result, error) {
		result := agent.Result{Model: "fixture", Thread: a.Phase, Turn: "turn", Text: "check the label"}
		switch a.Phase {
		case "implement":
			result.Text = `{"summary":"fix the label","edits":[{"path":"example.txt","content":"fixed\n"}]}`
		case "review":
			result.Text = `{"summary":"review of the literal label","findings":[]}`
		}
		return result, nil
	}
	a, err := Start(t.Context(), "personal", issue.Repository, issue)
	if err == nil {
		a, err = Continue(t.Context(), a.ID, "")
	}
	if err != nil || a.State != "completed" {
		t.Fatal(a.Summary, err)
	}
	ref, err := git(dir, "symbolic-ref", "HEAD")
	if err != nil {
		t.Fatal(err)
	}
	check, err := CheckCombinedAt(t.Context(), a.ID, ref, a.BaseSHA)
	if err != nil {
		t.Fatal(err)
	}
	pull := protocol.ObservedPull{Number: 71, Version: 3, Head: a.CandidateSHA, Base: a.BaseSHA, State: "OPEN", Checks: "SUCCESS", Target: "main"}
	var proof protocol.PreparedSignoff
	calls := 0
	accept := func(got protocol.PreparedSignoff) error {
		calls++
		if len(got.IndependentReview) != 64 || len(got.CombinedValidation) != 64 || (calls > 1 && got != proof) {
			t.Fatal("lost evidence across replay or cleanup", got)
		}
		proof = got
		return nil
	}
	if err := a.WithSignoffEvidence(t.Context(), pull, check.ID, accept); err != nil {
		t.Fatal(err)
	}
	if calls != 1 {
		t.Fatal("no evidence was prepared")
	}
	if err := CleanupIntegration(t.Context(), a.ID, check.ID); err != nil {
		t.Fatal(err)
	}
	if err := a.WithSignoffEvidence(t.Context(), pull, check.ID, accept); err != nil {
		t.Fatal(err)
	}
	moved := pull
	moved.Version++
	fresh, err := a.signoffEvidence(moved, check)
	if err != nil || fresh.IndependentReview == proof.IndependentReview || fresh.CombinedValidation == proof.CombinedValidation {
		t.Fatal("evidence did not bind inspection revision", err)
	}
	bad := check
	bad.CombinedSHA = strings.Repeat("a", 40)
	if _, err := a.signoffEvidence(pull, bad); err == nil {
		t.Fatal("changed combined commit accepted")
	}
	bad = check
	bad.Command = []string{"/bin/true"}
	bad.EvidenceSHA256 = bad.digest()
	if _, err := a.signoffEvidence(pull, bad); err == nil {
		t.Fatal("wrong validator accepted")
	}
	review := &a.Artifacts[len(a.Artifacts)-1]
	review.Summary = "changed verdict without a new receipt"
	if _, err := a.signoffEvidence(pull, check); err == nil {
		t.Fatal("changed report accepted")
	}
	review.ID = review.digest()
	updated, err := a.signoffEvidence(pull, check)
	if err != nil || updated.IndependentReview == proof.IndependentReview || updated.CombinedValidation == proof.CombinedValidation {
		t.Fatal("changed reviewer output reused the old evidence", err)
	}
	// A fresh non-passing result for the same target invalidates the earlier
	// passing result, even if a caller still holds the old check ID.
	superseding := check
	superseding.ID = strings.Repeat("d", 32)
	superseding.Status = "validation_failed"
	if err := superseding.save(); err != nil {
		t.Fatal(err)
	}
	if err := a.WithSignoffEvidence(t.Context(), pull, check.ID, accept); !errors.Is(err, ErrAuthorityStale) {
		t.Fatal("accepted stale green", err)
	}
	if err := a.WithSignoffEvidence(t.Context(), pull, superseding.ID, accept); err == nil || calls != 2 {
		t.Fatal("accepted newer failed check", err)
	}
}
