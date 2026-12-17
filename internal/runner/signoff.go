// SPDX-License-Identifier: MPL-2.0
package runner

import (
	"context"
	"crypto/sha256"
	"errors"
	"fmt"
	"slices"
	"strings"

	"github.com/lucasmkrx/bugsnitch/internal/protocol"
)

// Cleanup moves the tested commit into the archive. These housekeeping fields
// are mutable and have no bearing on the evidence collected by validation.
func (c IntegrationCheck) digest() string {
	c.EvidenceSHA256, c.CleanedAt, c.ArchiveRef, c.UpdatedAt = "", "", "", ""
	return evidenceDigest("integration-check/v1", c)
}

func evidenceDigest(kind string, payload any) string {
	return fmt.Sprintf("%x", sha256.Sum256([]byte("bugsnitch/"+kind+"\n"+encoded(payload))))
}

// Only the last check of this exact pair may authorize preparation. A newer
// failure, interruption or malformed result invalidates an older green check.
func LatestCombined(checks []IntegrationCheck, head, target string) (IntegrationCheck, bool) {
	for _, c := range slices.Backward(checks) {
		if c.CandidateSHA == head && c.TargetSHA == target {
			return c, true
		}
	}
	return IntegrationCheck{}, false
}

func (a Attempt) signoffEvidence(pull protocol.ObservedPull, c IntegrationCheck) (protocol.PreparedSignoff, error) {
	var empty protocol.PreparedSignoff
	if a.State != "completed" || a.Phase != "wrap_up" || a.Version < 1 || a.CandidateSHA == "" ||
		pull.State != "OPEN" || pull.Checks != "SUCCESS" || pull.Review == "CHANGES_REQUESTED" ||
		pull.Number < 1 || pull.Version < 1 || pull.Target == "" || pull.Base == "" || pull.Head != a.CandidateSHA ||
		c.Attempt != a.ID || c.Repository != a.Repository || c.Workspace != a.Workspace ||
		c.TargetSHA != pull.Base || c.CandidateSHA != pull.Head || c.CriteriaVersion != a.Issue.UpdatedAt {
		return empty, ErrAuthorityStale
	}
	cfg := a.Project.Config
	if !idPattern.MatchString(c.ID) || c.Status != "passed" || c.ExitCode == nil || *c.ExitCode != 0 ||
		!stewardOID.MatchString(c.CombinedSHA) || c.EvidenceSHA256 != c.digest() ||
		c.Policy != cfg.editPolicy() || c.ValidationSandbox != cfg.ValidationSandbox || !slices.Equal(c.Command, cfg.Validate) ||
		!cfg.ValidationRepair.passed(Artifact{ValidationSandbox: c.ValidationSandbox, CandidateSHA: c.CombinedSHA, ExitCode: c.ExitCode, PublicValidation: c.PublicValidation}) {
		return empty, errors.New("the latest combined check lacks matching validation evidence")
	}
	depth, reviewID, err := a.PassingReview(a.reviewBase())
	if err != nil {
		return empty, err
	}
	// Include the retained chain, including both deep reviewers, candidate
	// validation, earlier failed candidates and the repair decision if present.
	// Only the two digests and public inspection coordinates leave this device.
	ids := make([]string, 0, len(a.Artifacts))
	for _, f := range a.Artifacts {
		if f.Policy != cfg.editPolicy() || f.IssueVersion != a.Issue.UpdatedAt ||
			f.Phase == "validate" && (f.ValidationSandbox != cfg.ValidationSandbox || !slices.Equal(f.Command, cfg.Validate)) ||
			f.ID == reviewID && (f.ValidationID == "" || f.ReviewBase != a.reviewBase()) {
			return empty, errors.New("candidate evidence differs from its issue, validator or review base")
		}
		ids = append(ids, f.ID)
	}
	subject := evidenceDigest("signoff-subject/v1", map[string]any{
		"attempt": a.ID, "version": a.Version, "issue": a.Issue, "scope": a.LocalRunScope, "project": projectDigest(a.Project),
		"grant": a.UnattendedGrant, "reviewBase": a.reviewBase(), "inspectedPull": pull,
	})
	review := evidenceDigest("independent-review/v1", map[string]any{"subject": subject, "artifacts": ids, "repair": a.Repair, "review": reviewID, "depth": depth})
	combined := evidenceDigest("combined-validation/v1", map[string]any{"subject": subject, "review": review, "check": c.EvidenceSHA256})
	return protocol.PreparedSignoff{PullNumber: pull.Number, InspectionVersion: pull.Version, Base: pull.Base, IndependentReview: review, CombinedValidation: combined}, nil
}

// WithSignoffEvidence serializes the journal read and submission against new
// integration checks. The server separately verifies the current inspection.
func (a Attempt) WithSignoffEvidence(ctx context.Context, pull protocol.ObservedPull, checkID string, submit func(protocol.PreparedSignoff) error) error {
	unlock, err := attemptLock(a.ID)
	if err != nil {
		return err
	}
	defer unlock()
	current, err := Get(a.ID)
	if err != nil {
		return err
	}
	if current.Version != a.Version || current.CandidateSHA != a.CandidateSHA || current.UnattendedGrant != a.UnattendedGrant ||
		projectDigest(current.Project) != projectDigest(a.Project) {
		return ErrAuthorityStale
	}
	latest, err := query(fmt.Sprintf("SELECT id FROM journal_attempts WHERE workspace=%s AND repo=%s AND issue=%d ORDER BY generation DESC LIMIT 1;", literal(current.Workspace), literal(current.Repository), current.IssueNumber))
	if err != nil {
		return err
	}
	if strings.TrimSpace(string(latest)) != a.ID {
		return ErrAuthorityStale
	}
	registered, err := project(current.Workspace, current.Repository)
	if err != nil || projectDigest(registered) != projectDigest(current.Project) {
		return ErrAuthorityStale
	}
	if err = registered.Config.checkAdapter(); err != nil {
		return err
	}
	checks, err := Checks(current.ID)
	if err != nil {
		return err
	}
	c, ok := LatestCombined(checks, current.CandidateSHA, pull.Base)
	if !ok || c.ID != checkID {
		return ErrAuthorityStale
	}
	prepared, err := current.signoffEvidence(pull, c)
	if err != nil {
		return err
	}
	if err = ctx.Err(); err != nil {
		return err
	}
	return submit(prepared)
}
