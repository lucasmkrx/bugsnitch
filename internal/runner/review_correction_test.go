// SPDX-License-Identifier: MPL-2.0
package runner

import (
	"context"
	"errors"
	"fmt"
	"os"
	"path/filepath"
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
	for _, scenario := range []string{"first", "second", "held", "unversioned", "revoked", "stale", "reused", "invalid", "review-revoked", "other-grant"} {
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
					if scenario == "review-revoked" && edits == 2 && reviews == 2 {
						config.ReviewCorrectionLimit = 0
						register()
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
			if scenario == "other-grant" {
				plan.LocalRunScope = &protocol.RunScope{Device: "fixture", Project: "fixture", Policy: 1}
				plan.UnattendedGrant = "separate-authority"
				if err := plan.save(); err != nil {
					t.Fatal(err)
				}
			}
			var a Attempt
			if scenario == "unversioned" {
				a, err = Continue(t.Context(), plan.ID, "")
			} else {
				a, err = ContinueAt(t.Context(), plan.ID, "", plan.Version)
			}
			switch scenario {
			case "unversioned", "held", "other-grant":
				if err != nil || a.ReasonCode != protocol.ReviewCorrection || a.State != "waiting" || calls != map[string]int{"unversioned": 3, "held": 5, "other-grant": 3}[scenario] {
					t.Fatal(a.Summary, err, calls)
				}
			case "review-revoked":
				if !errors.Is(err, ErrAuthorityStale) || reviews != 2 || calls != 5 {
					t.Fatal("continued review after registration changed", a.Summary, err, calls)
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

// A pause during validation can leave an interrupted check in the journal.
// Continuing the attempt appends a new result, and only that result may
// support the next review.
func TestCorrectionAfterValidationResume(t *testing.T) {
	for _, stale := range []bool{false, true} {
		config := correctionConfig()
		a := Attempt{Project: Project{Config: config}, Summary: Summary{BaseSHA: "base"}, Rounds: 1}
		a.add(Artifact{Phase: "plan", Thread: "plan", Turn: "1", Model: "test"})
		a.CandidateSHA = "rejected"
		a.add(Artifact{Phase: "implement", Thread: "worker", Turn: "1", Model: "test"})
		a.add(Artifact{Phase: "validate", Command: config.Validate})
		ok := 0
		a.add(Artifact{Phase: "validate", Command: config.Validate, ExitCode: &ok})
		a.add(Artifact{Phase: "review", ReviewDepth: "standard", ReviewBase: a.BaseSHA, Thread: "first", Turn: "1", Model: "test",
			ValidationID: a.Artifacts[3].ID, Findings: []Finding{{Severity: "important", Location: "example.txt", Rationale: "Wrong value"}}})
		if err := a.checkCorrectionChain(true); err != nil {
			t.Fatal(err)
		}
		a.CandidateSHA = "corrected"
		a.add(Artifact{Phase: "implement", Thread: "correction", Turn: "1", Model: "test", ReviewCorrectionOf: a.Artifacts[4].ID})
		a.add(Artifact{Phase: "validate", Command: config.Validate})
		a.add(Artifact{Phase: "validate", Command: config.Validate, ExitCode: &ok})
		latest := a.Artifacts[7].ID
		if stale {
			latest = a.Artifacts[6].ID
		}
		a.add(Artifact{Phase: "review", ReviewDepth: "standard", ReviewBase: a.BaseSHA, Thread: "second", Turn: "1", Model: "test", ValidationID: latest})
		a.add(Artifact{Phase: "review", ReviewDepth: "deep", ReviewBase: a.BaseSHA, Thread: "third", Turn: "1", Model: "test", ValidationID: latest, SecondReviewOf: a.Artifacts[8].ID})
		if err := a.checkCorrectionChain(false); (err != nil) != stale {
			t.Fatalf("stale=%v err=%v", stale, err)
		}
	}
}

func TestCorrectionRequiresExactSensitivePathApproval(t *testing.T) {
	dir, issue := fixture(t)
	if err := os.WriteFile(filepath.Join(dir, "auth.go"), []byte("package example\n"), 0600); err != nil {
		t.Fatal(err)
	}
	if _, err := git(dir, "add", "--", "auth.go"); err != nil {
		t.Fatal(err)
	}
	if _, err := git(dir, "commit", "-m", "Sensitive fixture"); err != nil {
		t.Fatal(err)
	}
	cfg := correctionConfig()
	cfg.Files = append(cfg.Files, "auth.go")
	if err := AddProject("personal", issue.Repository, dir, cfg); err != nil {
		t.Fatal(err)
	}
	calls := 0
	modelTurn = func(_ context.Context, a *Attempt, _, _ string, _ any) (agent.Result, error) {
		calls++
		res := agent.Result{Thread: fmt.Sprint(calls), Turn: "t", Model: "test", Text: "Plan"}
		switch a.Phase {
		case "implement":
			res.Text = `{"summary":"First","edits":[{"path":"example.txt","content":"first\n"}]}`
			if a.Rounds > 0 {
				res.Text = `{"summary":"Sensitive","edits":[{"path":"auth.go","content":"package example\n// changed\n"}]}`
			}
		case "review":
			res.Text = `{"summary":"Clear","findings":[]}`
			if a.Rounds == 0 {
				res.Text = `{"summary":"Blocked","findings":[{"severity":"important","location":"example.txt","rationale":"Mismatch"}]}`
			}
		}
		return res, nil
	}
	a, err := Start(t.Context(), "personal", issue.Repository, issue)
	if err != nil {
		t.Fatal(err)
	}
	a, err = ContinueAt(t.Context(), a.ID, "", a.Version)
	if err != nil || a.ReasonCode != protocol.OwnerInputRequired || a.PendingSensitivePath != "auth.go" {
		t.Fatal(a.Summary, err)
	}
	head := a.CandidateSHA
	a, err = ContinueAt(t.Context(), a.ID, "Do not touch auth.go", a.Version)
	if err != nil || a.ReasonCode != protocol.OwnerInputRequired || a.CandidateSHA != head {
		t.Fatal("an unrelated answer authorized a sensitive correction", a.Summary, err)
	}
	a, err = ContinueAt(t.Context(), a.ID, "Allow auth.go", a.Version)
	if err != nil || a.State != "completed" || a.CandidateSHA == head {
		t.Fatal(a.Summary, err)
	}
}
