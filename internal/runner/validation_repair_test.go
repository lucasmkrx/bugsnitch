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
	"time"

	"github.com/lucasmkrx/bugsnitch/internal/agent"
	"github.com/lucasmkrx/bugsnitch/internal/protocol"
)

const fixtureAdapter = `#!/bin/sh
set -eu
echo "untrusted-diagnostic-not-for-model"
echo "untrusted-diagnostic-not-for-model" >&2
value=$(cat example.txt) || exit 2
case "$value" in
  fixed) exit 0 ;;
  outage) exit 1 ;;
  timeout) sleep 30; exit 40 ;;
  unknown) exit 41 ;;
  *) exit 40 ;;
esac
`

func repairProject(t *testing.T) (Project, Issue) {
	t.Helper()
	dir, issue := fixture(t)
	issue.GitHubID, issue.RequirementsDigest = 42, strings.Repeat("a", 64)
	adapter := filepath.Join(t.TempDir(), "check")
	if err := os.WriteFile(adapter, []byte(fixtureAdapter), 0700); err != nil {
		t.Fatal(err)
	}
	c := Config{AutoCorrect: true, Files: []string{"example.txt"}, Validate: []string{adapter}, ValidationSandbox: "isolated", ValidationTimeoutSeconds: 2,
		ValidationRepair: &ValidationRepair{Issue: issue.Number, Checks: []PublicCheck{{ID: "label.fixed", Criterion: issue.Criteria[0], File: "example.txt", Line: 1}}}}
	if err := AddProject("personal", issue.Repository, dir, c); err != nil {
		t.Fatal(err)
	}
	p, err := project("personal", issue.Repository)
	if err != nil {
		t.Fatal(err)
	}
	return p, issue
}

func TestBehaviorEvidenceRequiresRegisteredReceipt(t *testing.T) {
	p, issue := repairProject(t)
	candidate := strings.Repeat("b", 40)
	a := Attempt{Project: p, Issue: issue, Summary: Summary{Workspace: p.Workspace, Repository: p.Repository,
		BaseSHA: strings.Repeat("a", 40), CandidateSHA: candidate}}
	check := func(code int, err error) Artifact {
		return Artifact{Phase: "validate", Command: p.Config.Validate, CandidateSHA: candidate, ValidationSandbox: "isolated",
			ExitCode: &code, PublicValidation: p.Config.ValidationRepair.evidence(candidate, &code, err)}
	}
	for _, f := range []Artifact{check(0, nil), check(40, errPublicMismatch)} {
		a.add(f)
		e := a.Evidence[len(a.Evidence)-1]
		if e.BehaviorOutcome != f.PublicValidation.Outcome || e.BehaviorChecks != 1 ||
			strings.Contains(encoded(e), "label.fixed") || strings.Contains(encoded(e), "example.txt") ||
			strings.Contains(encoded(e), p.Config.Validate[0]) {
			t.Fatal("incorrect receipt projection", e)
		}
	}
	for name, corrupt := range map[string]func(*Artifact){
		"missing receipt":     func(f *Artifact) { f.PublicValidation = nil },
		"phase":               func(f *Artifact) { f.Phase = "review" },
		"command":             func(f *Artifact) { f.Command = []string{"other"} },
		"sandbox":             func(f *Artifact) { f.ValidationSandbox = "" },
		"exit":                func(f *Artifact) { *f.ExitCode = 1 },
		"candidate":           func(f *Artifact) { f.PublicValidation.CandidateSHA = a.BaseSHA },
		"registry":            func(f *Artifact) { f.PublicValidation.RegistrySHA256 = "" },
		"validator":           func(f *Artifact) { f.PublicValidation.ValidatorSHA256 = "" },
		"passed checks":       func(f *Artifact) { f.PublicValidation.Passed = []string{"different"} },
		"failure fingerprint": func(f *Artifact) { *f = check(40, errPublicMismatch); f.PublicValidation.Fingerprint = "" },
	} {
		f := check(0, nil)
		corrupt(&f)
		if result, count := a.behaviorEvidence(f); result != "" || count != 0 {
			t.Errorf("accepted invalid %s", name)
		}
	}
	a.Project.Path += "-unregistered"
	if result, count := a.behaviorEvidence(check(0, nil)); result != "" || count != 0 {
		t.Fatal("accepted stale registration")
	}
	a.Project = p
	if err := os.WriteFile(p.Config.Validate[0], []byte("#!/bin/sh\nexit 0\n"), 0700); err != nil {
		t.Fatal(err)
	}
	if result, count := a.behaviorEvidence(check(0, nil)); result != "" || count != 0 {
		t.Fatal("accepted changed validator")
	}
}

// Exercise the real journal, worktree, commits, sandbox and supervisor. Only the
// issue provider, authority and model adapters are deterministic test doubles.
func runRepair(t *testing.T, mode string) (Attempt, int, error) {
	t.Helper()
	p, issue := repairProject(t)
	before, after, check := BeforeTurn, AfterTurn, CheckWorker
	t.Cleanup(func() { BeforeTurn, AfterTurn, CheckWorker = before, after, check })
	BeforeStart = func(Summary) error { return nil }
	AfterFinish, AfterTurn = BeforeStart, BeforeStart
	BeforeTurn = func(context.Context, Summary) error { return nil }
	steps, turns, reviews := 0, 0, 0
	revoked := false
	CheckWorker = func(context.Context, Summary, bool) (time.Duration, error) {
		if revoked {
			return 0, ErrAuthorityStale
		}
		return time.Minute, nil
	}
	grant := UnattendedAuthority{GrantID: "grant", Digest: projectDigest(p), Corrections: mode != "unauthorized", TakeTurn: func(context.Context) error {
		if turns == 2 && mode == "budget" {
			return ErrUnattendedBudget
		}
		turns++
		return nil
	}}
	modelTurn = func(_ context.Context, a *Attempt, instruction, payload string, _ any) (agent.Result, error) {
		if strings.Contains(payload, "untrusted-diagnostic") || strings.Contains(payload, "private-review") {
			t.Fatal("worker received logs or another review")
		}
		r := agent.Result{Thread: fmt.Sprintf("thread-%d", turns), Turn: "turn", Model: "fixture"}
		switch a.Phase {
		case "plan":
			if !strings.Contains(payload, "label.fixed") {
				t.Fatal("missing operator check registry")
			}
			r.Text = `{"summary":"Verify label.fixed","disposition":"ready","question":""}`
		case "implement":
			steps++
			value := "wrong"
			if steps == 1 {
				switch mode {
				case "outage", "timeout", "unknown":
					value = mode
				case "mutated":
					if err := os.WriteFile(p.Config.Validate[0], []byte("#!/bin/sh\nexit 0\n"), 0700); err != nil {
						t.Fatal(err)
					}
				}
			} else {
				if steps != 2 || a.Repair == nil || !strings.Contains(payload, `"publicFailure"`) || !strings.Contains(payload, `"check":"label.fixed"`) {
					t.Fatal("unbound or repeated correction")
				}
				saved, err := Get(a.ID)
				if err != nil || saved.Repair == nil || saved.Repair.Confirmation == "" {
					t.Fatal("repair was not durable before model dispatch", err)
				}
				value = "fixed"
				if mode == "repeat" {
					value = "still-wrong"
				}
				if mode == "revoke" {
					revoked = true
				}
			}
			r.Text = fmt.Sprintf(`{"summary":"Update label","edits":[{"path":"example.txt","content":"%s\n"}]}`, value)
		case "review":
			reviews++
			if !strings.Contains(instruction, "disprove") || !strings.Contains(payload, `"passed":["label.fixed"]`) {
				t.Fatal("missing independent disproof assignment or check evidence")
			}
			r.Text = `{"summary":"private-review","findings":[],"disproof":[{"check":"label.fixed","probe":"The exact literal excludes trailing whitespace.","result":"supported"}]}`
			if reviews == 2 {
				switch mode {
				case "missing":
					r.Text = `{"summary":"review","findings":[]}`
				case "refuted":
					r.Text = strings.Replace(r.Text, "supported", "refuted", 1)
				case "same-thread":
					r.Thread = "thread-4"
				}
			}
		default:
			t.Fatal("unexpected phase", a.Phase)
		}
		return r, nil
	}
	scope := protocol.RunScope{Device: "fixture", Project: "selected", Plan: "approved", Policy: 1}
	a, err := StartUnattendedPass(t.Context(), "personal", issue, scope, grant, func(Summary) {})
	if strings.Contains(encoded(a), "untrusted-diagnostic") {
		t.Fatal("validator output escaped to the journal")
	}
	return a, turns, err
}

func TestValidationRepairRehearsal(t *testing.T) {
	if os.Getenv("BUGSNITCH_TEST_ISOLATED_VALIDATOR") != "1" {
		t.Skip("requires host sandbox permissions")
	}
	a, turns, err := runRepair(t, "success")
	if err != nil || a.State != "completed" || turns != 5 || a.Rounds != 1 || a.Repair == nil || len(a.Artifacts) != 8 {
		t.Fatal(a.Summary, turns, err)
	}
	first, confirm, passed := a.Artifacts[2], a.Artifacts[3], a.Artifacts[5]
	summaries, err := Summaries()
	if err != nil || len(summaries) != 1 || len(summaries[0].Evidence) != len(a.Artifacts) {
		t.Fatal("missing journaled stages", err)
	}
	for i, stage := range summaries[0].Evidence {
		expected := map[int]string{2: "behavior_mismatch", 3: "behavior_mismatch", 5: "passed"}[i]
		if stage.BehaviorOutcome != expected || (expected != "" && stage.BehaviorChecks != 1) || (expected == "" && stage.BehaviorChecks != 0) {
			t.Fatal("invalid journaled check summary", stage)
		}
	}
	if a.Repair.FirstValidation != first.ID || a.Repair.Confirmation != confirm.ID || first.ID == confirm.ID ||
		first.CandidateSHA != confirm.CandidateSHA || first.CandidateSHA == passed.CandidateSHA || passed.CandidateSHA != a.CandidateSHA ||
		first.PublicValidation.Fingerprint == "" || first.PublicValidation.Fingerprint != confirm.PublicValidation.Fingerprint ||
		*first.ExitCode != 40 || *confirm.ExitCode != 40 || !a.Project.Config.ValidationRepair.passed(passed) {
		t.Fatal("unbound public validation evidence")
	}
	depth, receipt, err := a.PassingReview(a.BaseSHA)
	if err != nil || depth != "deep" || receipt != a.Artifacts[7].ID {
		t.Fatal(depth, receipt, err)
	}
	t.Logf("Wrong candidate %s failed %s twice. Repaired candidate %s passed, with two independent reviews in %d total model turns. Adapter SHA256 %s.", first.CandidateSHA, a.Repair.Failure.Check, a.CandidateSHA, turns, a.Repair.Failure.ValidatorSHA256)
	if path := os.Getenv("BUGSNITCH_REPAIR_RECEIPT"); path != "" {
		// Export only the synthetic label fixture. Production attempts may
		// contain private source, so this is deliberately test-only.
		label := func(revision string) string {
			value, err := git(a.Worktree, "show", revision+":example.txt")
			if err != nil {
				t.Fatal(err)
			}
			return strings.TrimSuffix(value, "\n")
		}
		var reviews []map[string]any
		for _, review := range a.Artifacts[6:] {
			reviews = append(reviews, map[string]any{
				"id": review.ID, "thread": review.Thread, "validation": review.ValidationID,
				"candidate": review.CandidateSHA, "probes": review.Disproof,
			})
		}
		if !filepath.IsAbs(path) {
			t.Fatal("BUGSNITCH_REPAIR_RECEIPT must be an absolute path to a new file")
		}
		f, err := os.OpenFile(path, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			t.Fatal(err)
		}
		_, err = fmt.Fprintln(f, encoded(map[string]any{
			"version": 1, "attempt": a.ID, "firstCandidate": first.CandidateSHA, "candidate": a.CandidateSHA,
			"turns": turns, "reviews": 2, "adapterSha256": a.Repair.Failure.ValidatorSHA256, "failures": 2,
			"verified": true, "fingerprint": a.Repair.Failure.Fingerprint, "validationId": passed.ID,
			"reviewIds": []string{a.Artifacts[6].ID, receipt}, "check": a.Repair.Failure.Check,
			"values":         []string{label(first.CandidateSHA), label(a.CandidateSHA)},
			"checks":         []*PublicValidation{first.PublicValidation, confirm.PublicValidation, passed.PublicValidation},
			"reviewEvidence": reviews,
		}))
		if err := errors.Join(err, f.Close()); err != nil {
			t.Fatal(err)
		}
	}
	a.Artifacts[6].Disproof = nil
	if _, _, err = a.PassingReview(a.BaseSHA); err == nil {
		t.Fatal("accepted missing first reviewer evidence")
	}
}

func TestValidationRepairStops(t *testing.T) {
	if os.Getenv("BUGSNITCH_TEST_ISOLATED_VALIDATOR") != "1" {
		t.Skip("requires host sandbox permissions")
	}
	for _, tc := range []struct {
		mode   string
		turns  int
		reason string
	}{
		{"repeat", 3, "same failure"}, {"revoke", 3, "authority"}, {"budget", 2, "allowance_exhausted"},
		{"timeout", 2, "timed out"}, {"outage", 2, "exited 1"}, {"unknown", 2, "behavioral mismatch"},
		{"unauthorized", 2, "correction permission"}, {"mutated", 2, "adapter changed"},
		{"missing", 5, "disproof"}, {"refuted", 5, "review_correction"}, {"same-thread", 5, "distinct review threads"},
	} {
		t.Run(tc.mode, func(t *testing.T) {
			a, turns, err := runRepair(t, tc.mode)
			if turns != tc.turns || a.State == "completed" || a.PRBody != "" || !strings.Contains(a.Message+" "+a.ReasonCode, tc.reason) {
				t.Fatal(a.Summary, turns, a.Message, err)
			}
			if _, _, err := a.PassingReview(a.BaseSHA); err == nil {
				t.Fatal("failed attempt returned publication evidence")
			}
		})
	}
}

func TestValidationRepairInvalidSubject(t *testing.T) {
	p, issue := repairProject(t)
	issue.Criteria = append(issue.Criteria, "a missing check")
	if _, err := Start(t.Context(), p.Workspace, p.Repository, issue); err == nil || !strings.Contains(err.Error(), "approved criteria") {
		t.Fatal("admitted incomplete registry", err)
	}
	if err := os.WriteFile(p.Config.Validate[0], []byte("#!/bin/sh\nexit 0\n"), 0700); err != nil {
		t.Fatal(err)
	}
	if err := p.Config.checkAdapter(); !errors.Is(err, errChangedValidator) {
		t.Fatal("accepted changed adapter", err)
	}
	if _, err := probeProjectValidator(t.Context(), p); !errors.Is(err, errChangedValidator) {
		t.Fatal("native supervisor accepted changed adapter", err)
	}
}
