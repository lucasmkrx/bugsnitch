// SPDX-License-Identifier: MPL-2.0
package runner

import (
	"context"
	"errors"
	"slices"
)

// Verify the retained chain even for the rejected parent. A correction must
// descend from a blocking verdict, never a failed validator or a missing review.
func (a *Attempt) checkCorrectionChain(rejected bool) error {
	bad := errors.New("incomplete or mismatched review correction evidence")
	history := a.Artifacts
	if len(history) < 4 || history[0].Phase != "plan" {
		return bad
	}
	threads := make(map[string]bool)
	for _, f := range history {
		if f.ID == "" || f.ID != f.digest() || f.BaseSHA != a.BaseSHA || f.IssueVersion != a.Issue.UpdatedAt {
			return bad
		}
		if f.Phase != "validate" {
			if f.Thread == "" || f.Turn == "" || f.Model == "" || threads[f.Thread] {
				return errors.New("review correction requires fresh, attributable worker and review threads")
			}
			threads[f.Thread] = true
		}
	}
	var parent, block string
	rounds := 0
	for pending := history[1:]; ; {
		if len(pending) < 3 {
			return bad
		}
		imp := pending[0]
		head := imp.CandidateSHA
		if imp.Phase != "implement" || head == "" || head == parent || head == a.BaseSHA || imp.ReviewCorrectionOf != block {
			return bad
		}
		// A pause can interrupt validation. Bind reviews exclusively to
		// the latest check, retaining the interrupted attempts for audit.
		pending = pending[1:]
		var check Artifact
		for len(pending) > 0 && pending[0].Phase == "validate" {
			check, pending = pending[0], pending[1:]
			if check.CandidateSHA != head || check.ValidationSandbox != a.Project.Config.ValidationSandbox ||
				!slices.Equal(check.Command, a.Project.Config.Validate) {
				return bad
			}
		}
		if len(pending) == 0 || check.ExitCode == nil || *check.ExitCode != 0 {
			return bad
		}
		first := pending[0]
		match := func(f Artifact, depth, previous string) bool {
			return f.Phase == "review" && f.CandidateSHA == head && f.ReviewBase == a.reviewBase() &&
				f.ValidationID == check.ID && f.ReviewDepth == depth && f.SecondReviewOf == previous
		}
		if !match(first, "standard", "") {
			return bad
		}
		pending = pending[1:]
		last := first
		if !blockingReview(first) {
			if len(pending) == 0 || !match(pending[0], "deep", first.ID) {
				return bad
			}
			last, pending = pending[0], pending[1:]
		}
		blocked := blockingReview(last)
		if blocked {
			rounds++
		}
		if len(pending) == 0 {
			if head != a.CandidateSHA || blocked != rejected || rounds != a.Rounds {
				return bad
			}
			return nil
		}
		if !blocked {
			return bad
		}
		parent, block = head, last.ID
	}
}

func (a *Attempt) rejectedReview(ctx context.Context) (Artifact, error) {
	if err := boundary(ctx, a.ID); err != nil {
		return Artifact{}, err
	}
	if err := a.checkCorrectionChain(true); err != nil {
		return Artifact{}, err
	}
	if err := a.checkRepairSubject(); err != nil {
		return Artifact{}, err
	}
	if err := verifyIssue(ctx, a.Issue); err != nil {
		return Artifact{}, err
	}
	return a.Artifacts[len(a.Artifacts)-1], nil
}
