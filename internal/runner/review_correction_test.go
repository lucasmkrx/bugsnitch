// SPDX-License-Identifier: MPL-2.0
package runner

import (
	"context"
	"errors"
	"fmt"
	"strings"
	"testing"

	"github.com/lucasmkrx/bugsnitch/internal/agent"
	"github.com/lucasmkrx/bugsnitch/internal/protocol"
)

func correctionConfig() Config {
	return Config{Files: []string{"example.txt"}, Validate: []string{"/bin/sh", "-c", "test -s example.txt"},
		AutoCorrect: true, ReviewDepth: "deep", ReviewCorrectionLimit: 1}
}

func TestReviewCorrectionRegistration(t *testing.T) {
	dir, issue := fixture(t)
	for _, change := range []func(*Config){
		func(c *Config) { c.AutoCorrect = false },
		func(c *Config) { c.ReviewDepth = "standard" },
		func(c *Config) { c.ReviewCorrectionLimit = -1 },
		func(c *Config) { c.ReviewCorrectionLimit = 2 },
		func(c *Config) { c.ValidationRepair = &ValidationRepair{} },
	} {
		c := correctionConfig()
		change(&c)
		if err := AddProject("personal", issue.Repository, dir, c); err == nil || !strings.Contains(err.Error(), "reviewCorrectionLimit") {
			t.Fatal("invalid correction registration", err)
		}
	}
}

func TestBoundedReviewCorrection(t *testing.T) {
	for _, scenario := range []string{"first", "second", "held", "unversioned", "revoked", "stale", "reused", "invalid"} {
		t.Run(scenario, func(t *testing.T) {
			dir, issue := fixture(t)
			config := correctionConfig()
			if scenario == "invalid" {
				config.Validate[2] = "test \"$(cat example.txt)\" = first"
			}
			register := func() {
				if err := AddProject("personal", issue.Repository, dir, config); err != nil {
					t.Fatal(err)
				}
			}
			register()
			calls, edits, reviews := 0, 0, 0
			modelTurn = func(_ context.Context, a *Attempt, _, payload string, _ any) (agent.Result, error) {
				calls++
				res := agent.Result{Thread: fmt.Sprint(calls), Turn: "t", Model: "fixture", Text: "Plan"}
				switch a.Phase {
				case "implement":
					edits++
					text := "first"
					if edits == 2 {
						if !strings.Contains(payload, "rejectedDiff") || !strings.Contains(payload, "missed boundary") || !strings.Contains(payload, "+first") {
							t.Fatal("missing rejected diff or finding")
						}
						text = "fixed"
						if scenario == "revoked" {
							config.ReviewCorrectionLimit = 0
							register()
						}
					}
					res.Text = fmt.Sprintf(`{"summary":"Apply change","edits":[{"path":"example.txt","content":"%s\n"}]}`, text)
				case "review":
					reviews++
					if strings.Contains(payload, "missed boundary") {
						t.Fatal("reviewer saw previous verdict")
					}
					res.Text = `{"summary":"Checked","findings":[]}`
					if (edits == 1 && (scenario != "second" || reviews == 2)) || scenario == "held" {
						res.Text = `{"summary":"Blocked","findings":[{"severity":"important","location":"example.txt","rationale":"missed boundary"}]}`
						if scenario == "stale" {
							verifyIssue = func(context.Context, Issue) error { return ErrAuthorityStale }
						}
					}
					if scenario == "reused" && edits == 2 && reviews == 2 {
						res.Thread = "3"
					}
				}
				return res, nil
			}
			plan, err := Start(t.Context(), "personal", issue.Repository, issue)
			if err != nil || plan.ReasonCode != protocol.PlanReviewRequired {
				t.Fatal(plan.Summary, err)
			}
			var a Attempt
			if scenario == "unversioned" {
				a, err = Continue(t.Context(), plan.ID, "")
			} else {
				a, err = ContinueAt(t.Context(), plan.ID, "", plan.Version)
			}
			switch scenario {
			case "unversioned", "held":
				if err != nil || a.ReasonCode != protocol.ReviewCorrection || a.State != "waiting" || calls != map[string]int{"unversioned": 3, "held": 5}[scenario] {
					t.Fatal(a.Summary, err, calls)
				}
			case "revoked", "stale":
				if !errors.Is(err, ErrAuthorityStale) || len(a.Artifacts) != 4 || calls != map[string]int{"revoked": 4, "stale": 3}[scenario] {
					t.Fatal(a.Summary, err, calls)
				}
			case "invalid":
				if err == nil || a.Phase != "validate" || reviews != 1 {
					t.Fatal("failed revalidation went to review", a.Summary, err)
				}
			case "reused":
				if err == nil || a.State == "completed" {
					t.Fatal("accepted a reviewer from rejected round")
				}
			default:
				if err != nil || a.State != "completed" || a.Rounds != 1 || calls != map[string]int{"first": 6, "second": 7}[scenario] {
					t.Fatal(a.Summary, err, calls)
				}
				if _, err := ContinueAt(t.Context(), plan.ID, "", plan.Version); err == nil || edits != 2 {
					t.Fatal("replayed approval")
				}
				i := len(a.Artifacts) - 4
				prior, imp := a.Artifacts[i-1], &a.Artifacts[i]
				parent, err := git(a.Worktree, "rev-parse", a.CandidateSHA+"^")
				if err != nil || prior.CandidateSHA != parent || imp.ReviewCorrectionOf != prior.ID {
					t.Fatal("broken corrective lineage", err)
				}
				if depth, _, err := a.PassingReview(a.BaseSHA); err != nil || depth != "deep" {
					t.Fatal(depth, err)
				}
				imp.ReviewCorrectionOf = a.Artifacts[0].ID
				imp.ID = imp.digest()
				if _, _, err := a.PassingReview(a.BaseSHA); err == nil {
					t.Fatal("accepted a relinked rejection")
				}
			}
		})
	}
}
