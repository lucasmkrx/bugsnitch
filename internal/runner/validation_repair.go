// SPDX-License-Identifier: MPL-2.0
package runner

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"io"
	"os"
	"reflect"
	"regexp"
	"slices"
	"strings"
)

// ValidationRepair is operator-controlled and part of the unattended project
// digest. One self-contained validator runs all checks for one approved issue.
type ValidationRepair struct {
	Issue           int           `json:"issue"`
	Checks          []PublicCheck `json:"checks"`
	ValidatorSHA256 string        `json:"validatorSha256,omitempty"`
}

type PublicCheck struct {
	ID        string `json:"id"`
	Criterion string `json:"criterion"`
	File      string `json:"file"`
	Line      int    `json:"line"`
}

// Only the native result code selects a check. No bytes from the candidate's
// output, stderr, stack traces, or test names are accepted into this record.
type PublicValidation struct {
	Version         int      `json:"version"`
	CandidateSHA    string   `json:"candidateSha"`
	ValidatorSHA256 string   `json:"validatorSha256"`
	RegistrySHA256  string   `json:"registrySha256"`
	Outcome         string   `json:"outcome"`
	Passed          []string `json:"passed,omitempty"`
	Check           string   `json:"check,omitempty"`
	File            string   `json:"file,omitempty"`
	Line            int      `json:"line,omitempty"`
	Fingerprint     string   `json:"fingerprint,omitempty"`
}

type RepairDecision struct {
	Failure         PublicValidation `json:"failure"`
	FirstValidation string           `json:"firstValidation"`
	Confirmation    string           `json:"confirmation"`
}

var errChangedValidator = errors.New("public validation adapter changed or unavailable; review and register its exact bytes again")
var publicID = regexp.MustCompile(`^[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$`)
var publicPath = regexp.MustCompile(`^[a-zA-Z0-9_./-]{1,240}$`)

func adapterDigest(path string) (string, error) {
	const limit = 16 << 20
	info, err := os.Lstat(path)
	if err != nil || !info.Mode().IsRegular() || info.Mode()&0111 == 0 || info.Size() <= 0 || info.Size() > limit {
		return "", errChangedValidator
	}
	f, err := os.Open(path)
	if err != nil {
		return "", errChangedValidator
	}
	defer f.Close()
	h := sha256.New()
	n, err := io.Copy(h, io.LimitReader(f, limit+1))
	if err != nil || n != info.Size() {
		return "", errChangedValidator
	}
	return fmt.Sprintf("%x", h.Sum(nil)), nil
}

func (c *Config) pinValidationRepair() error {
	if c.ValidationRepair == nil {
		return nil
	}
	p := *c.ValidationRepair
	if !c.AutoCorrect || c.ValidationSandbox != "isolated" || len(c.Validate) != 1 || len(c.EditDirectories) != 0 {
		return errors.New("validationRepair requires autoCorrect, isolated validation, explicit files and a single standalone validator without arguments")
	}
	for _, file := range c.Files {
		if protectedChange(file) {
			return errors.New("validationRepair cannot authorize sensitive paths")
		}
	}
	if p.Issue < 1 || len(p.Checks) < 1 || len(p.Checks) > 32 {
		return errors.New("validationRepair requires an issue and 1–32 public checks")
	}
	seen := map[string]bool{}
	for _, check := range p.Checks {
		if !publicID.MatchString(check.ID) || seen[check.ID] || strings.TrimSpace(check.Criterion) == "" || len(check.Criterion) > 2048 ||
			!publicPath.MatchString(check.File) || !c.allowsFile(check.File) || check.Line < 1 || check.Line > 65536 {
			return errors.New("public checks require unique IDs, acceptance criteria and an approved source location")
		}
		seen[check.ID] = true
	}
	digest, err := adapterDigest(c.Validate[0])
	if err != nil || (p.ValidatorSHA256 != "" && p.ValidatorSHA256 != digest) {
		return errChangedValidator
	}
	p.ValidatorSHA256 = digest
	c.ValidationRepair = &p
	return nil
}

func (c Config) checkAdapter() error {
	if p := c.ValidationRepair; p != nil {
		if len(c.Validate) != 1 || p.ValidatorSHA256 == "" || c.ValidationSandbox != "isolated" {
			return errChangedValidator
		}
		if digest, err := adapterDigest(c.Validate[0]); err != nil || digest != p.ValidatorSHA256 {
			return errChangedValidator
		}
	}
	return nil
}

func (p *ValidationRepair) matches(i Issue) bool {
	if p.Issue != i.Number || len(p.Checks) != len(i.Criteria) {
		return false
	}
	for n, check := range p.Checks {
		if check.Criterion != i.Criteria[n] {
			return false
		}
	}
	return true
}

// Changes to project registration, authorization or validator invalidate the
// current subject. The native launcher independently measures the exact copy.
func (a *Attempt) checkRepairSubject() error {
	if p := a.Project.Config.ValidationRepair; p != nil || a.Project.Config.ReviewCorrectionLimit == 1 {
		current, err := project(a.Workspace, a.Repository)
		if err != nil || projectDigest(current) != projectDigest(a.Project) || p != nil && !p.matches(a.Issue) {
			return ErrAuthorityStale
		}
		return a.Project.Config.checkAdapter()
	}
	return nil
}

func (p *ValidationRepair) evidence(candidate string, code *int, err error) *PublicValidation {
	if p == nil || code == nil {
		return nil
	}
	v := &PublicValidation{Version: 1, CandidateSHA: candidate, ValidatorSHA256: p.ValidatorSHA256,
		RegistrySHA256: fmt.Sprintf("%x", sha256.Sum256([]byte(encoded(p))))}
	switch {
	case err == nil && *code == 0:
		v.Outcome = "passed"
		for _, c := range p.Checks {
			v.Passed = append(v.Passed, c.ID)
		}
	// A joined error (including lease loss) cannot authorize repair.
	case err == errPublicMismatch && *code >= 40 && *code-40 < len(p.Checks):
		check := p.Checks[*code-40]
		v.Outcome, v.Check, v.File, v.Line = "behavior_mismatch", check.ID, check.File, check.Line
		v.Fingerprint = fmt.Sprintf("%x", sha256.Sum256([]byte(v.RegistrySHA256+":"+v.Outcome+":"+check.ID)))
	default:
		return nil
	}
	return v
}

func (p *ValidationRepair) passed(f Artifact) bool {
	if p == nil {
		return true
	}
	expected := p.evidence(f.CandidateSHA, f.ExitCode, nil)
	v := f.PublicValidation
	return f.ValidationSandbox == "isolated" && v != nil && expected != nil && expected.Outcome == "passed" &&
		v.Version == expected.Version && v.Outcome == expected.Outcome && v.ValidatorSHA256 == expected.ValidatorSHA256 &&
		v.CandidateSHA == f.CandidateSHA && v.RegistrySHA256 == expected.RegistrySHA256 && slices.Equal(v.Passed, expected.Passed)
}

// Project a verified receipt once, while its registration and validator are
// still available. Sync never needs the check names, paths or diagnostics.
func (a *Attempt) behaviorEvidence(f Artifact) (string, int) {
	c := a.Project.Config
	p, v := c.ValidationRepair, f.PublicValidation
	if v == nil || p == nil || !c.AutoCorrect || len(p.Checks) < 1 || len(p.Checks) > 32 ||
		f.Phase != "validate" || f.ValidationSandbox != "isolated" || !slices.Equal(f.Command, c.Validate) ||
		f.CandidateSHA != a.CandidateSHA || !stewardOID.MatchString(f.CandidateSHA) || f.CandidateSHA == a.BaseSHA ||
		len(f.ChangedFiles) != 0 || len(f.Findings) != 0 {
		return "", 0
	}
	var err error
	if v.Outcome == "behavior_mismatch" {
		err = errPublicMismatch
	}
	if !reflect.DeepEqual(v, p.evidence(f.CandidateSHA, f.ExitCode, err)) || a.checkRepairSubject() != nil {
		return "", 0
	}
	return v.Outcome, len(p.Checks)
}

func (a *Attempt) authorizeRepair(ctx context.Context) error {
	grant, ok := ctx.Value(unattendedKey{}).(unattendedPass)
	// Portal-created grants always allow review corrections. Only an explicit
	// local-unattended --allow-corrections may authorize a validation repair.
	if !ok || grant.firstAttemptID != "" || !grant.corrections || grant.grantID == "" || grant.grantID != a.UnattendedGrant ||
		grant.takeTurn == nil || grant.projectDigest != projectDigest(a.Project) || a.LocalRunScope == nil ||
		a.Project.Config.ValidationRepair == nil || !a.Project.Config.AutoCorrect || a.Steward != nil || a.OwnerQuestion != "" {
		return errors.New("a current unattended grant with correction permission is required for public validation repair")
	}
	if err := boundary(ctx, a.ID); err != nil {
		return err
	}
	if err := a.checkRepairSubject(); err != nil {
		return err
	}
	if err := verifyIssue(ctx, a.Issue); err != nil {
		return err
	}
	if duration, err := lease(ctx, subject(a), false); err != nil {
		return err
	} else if duration <= 0 {
		return ErrDeviceUnauthorized
	}
	return nil
}

// A single grant can consume exactly one repair for this issue. Only the live
// stack which durably reserved the correction can enter the implementation.
func repairCandidate(ctx context.Context, a *Attempt, first Artifact) error {
	failure := first.PublicValidation
	if a.Repair != nil {
		if a.Repair.Failure.Fingerprint == failure.Fingerprint {
			return errors.New("public check repeated the same failure after repair; owner inspection required")
		}
		return errors.New("public validation repair already consumed; owner inspection required")
	}
	if a.Rounds != 0 {
		return errors.New("a reviewed revision cannot start another automatic repair")
	}
	if err := a.authorizeRepair(ctx); err != nil {
		return err
	}
	if err := a.save(); err != nil {
		return err
	}
	// Reproduce on the same verified clean tree with a fresh, isolated process
	// and scratch directory. A flaky success never advances to review.
	if err := runCandidateCheck(ctx, a); err != errPublicMismatch {
		if err != nil {
			return err
		}
		return errors.New("public failure did not reproduce; owner inspection required")
	}
	confirm := a.Artifacts[len(a.Artifacts)-1]
	if confirm.PublicValidation == nil || confirm.PublicValidation.Fingerprint != failure.Fingerprint ||
		first.CandidateSHA != a.CandidateSHA || confirm.CandidateSHA != a.CandidateSHA {
		return errors.New("public failure changed on reproduction; owner inspection required")
	}
	if err := a.authorizeRepair(ctx); err != nil {
		return err
	}
	a.Repair = &RepairDecision{Failure: *failure, FirstValidation: first.ID, Confirmation: confirm.ID}
	a.Rounds++
	if err := stage(a, "implement"); err != nil {
		return err
	}
	return implementCandidate(ctx, a, true, true)
}
