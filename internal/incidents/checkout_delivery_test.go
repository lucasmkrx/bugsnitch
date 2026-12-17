// SPDX-License-Identifier: MPL-2.0
package incidents_test

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/rsa"
	"crypto/x509"
	"database/sql"
	"encoding/json"
	"encoding/pem"
	"errors"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/lucasmkrx/bugsnitch/internal/github"
	"github.com/lucasmkrx/bugsnitch/internal/integration"
	"github.com/lucasmkrx/bugsnitch/internal/runner"
	"github.com/lucasmkrx/bugsnitch/internal/storage"
	"github.com/lucasmkrx/bugsnitch/internal/testgithub"
)

type draftWorkerInput struct{ Schema, Origin, Key string }

// Run the normal draft worker in a separate process. The parent kills it
// between the provider accepting the PR and the worker receiving a reply.
func TestCheckoutDraftWorker(t *testing.T) {
	if os.Getenv("BUGSNITCH_CHECKOUT_CHILD") != "1" {
		t.Skip("subprocess of checkout acceptance")
	}
	var in draftWorkerInput
	if err := json.NewDecoder(os.Stdin).Decode(&in); err != nil {
		t.Fatal(err)
	}
	dsn, err := url.Parse(os.Getenv("BUGSNITCH_TEST_DATABASE_URL"))
	if err != nil || !strings.HasPrefix(in.Schema, "test_incidents_") {
		t.Fatal("expected disposable fixture")
	}
	q := dsn.Query()
	q.Set("search_path", in.Schema)
	dsn.RawQuery = q.Encode()
	db, err := storage.Open(t.Context(), dsn.String())
	if err != nil {
		t.Fatal(err)
	}
	defer db.Close()
	app, err := github.NewLoopbackFixture("fixture", in.Key, in.Origin)
	if err != nil {
		t.Fatal(err)
	}
	claim, err := storage.ClaimJob(t.Context(), db, "draft")
	if err != nil {
		t.Fatal(err)
	}
	if err = (integration.Store{DB: db, App: app}).SyncDraft(t.Context(), claim); err != nil {
		t.Fatal(err)
	}
}

func exerciseDraftRecovery(t *testing.T, db *sql.DB, a runner.Attempt) int64 {
	t.Helper()
	ctx, cancel := context.WithTimeout(t.Context(), 45*time.Second)
	defer cancel()
	query := func(stmt string, args ...any) {
		t.Helper()
		if _, err := db.ExecContext(ctx, stmt, args...); err != nil {
			t.Fatal(err)
		}
	}
	query(`INSERT INTO devices(id,workspace_id,name,platform) VALUES('checkout','personal','checkout','test');
        INSERT INTO device_projects(workspace_id,device_id,project_id) VALUES('personal','checkout','p');
        UPDATE projects SET allow_draft_pr=true WHERE id='p'`)
	evidence, err := json.Marshal(a.Evidence)
	if err != nil {
		t.Fatal(err)
	}
	query(`INSERT INTO attempt_reports(id,workspace_id,project_id,device_id,issue_number,base_sha,candidate_sha,phase,state,version,evidence,issue_updated_at)
        VALUES($1,'personal','p','checkout',$2,$3,$4,$5,$6,$7,$8,$9)`, a.ID, a.Issue.Number, a.BaseSHA, a.CandidateSHA, a.Phase, a.State, a.Version, string(evidence), a.Issue.UpdatedAt)

	branch := "bugsnitch/" + a.ID
	remote := t.TempDir()
	checkoutGit(t, remote, "init", "--bare", "-b", "main")
	checkoutGit(t, a.Worktree, "push", "--atomic", remote, a.BaseSHA+":refs/heads/main", a.CandidateSHA+":refs/heads/"+branch)
	refs := map[string]string{}
	for _, ref := range []string{"main", branch} {
		refs[ref] = strings.TrimSpace(string(checkoutGit(t, remote, "rev-parse", "refs/heads/"+ref)))
	}
	key, err := rsa.GenerateKey(rand.Reader, 2048)
	if err != nil {
		t.Fatal(err)
	}
	in := draftWorkerInput{Key: filepath.Join(t.TempDir(), "fixture.pem")}
	write(t, in.Key, pem.EncodeToMemory(&pem.Block{Type: "RSA PRIVATE KEY", Bytes: x509.MarshalPKCS1PrivateKey(key)}))
	if err = db.QueryRowContext(ctx, "SELECT current_schema()").Scan(&in.Schema); err != nil {
		t.Fatal(err)
	}

	accepted := make(chan struct{})
	interrupted := make(chan struct{})
	var creates atomic.Int32
	var saved string // testgithub serializes requests
	const repo = "/repos/example/disposable/"
	type obj = map[string]any
	in.Origin = testgithub.Serve(t, func(r *http.Request) (*http.Response, error) {
		var result any
		status := 200
		switch r.Method + " " + r.URL.Path {
		case "GET /app":
			result = obj{"id": 50, "slug": "checkout-fixture"}
		case "POST /app/installations/88/access_tokens":
			status, result = 201, obj{"token": "checkout-fixture-token"}
		case "GET /repositories/99":
			result = obj{"id": 99, "full_name": a.Issue.Repository}
		case "GET " + repo + "issues/7":
			result = obj{"id": 55, "number": 7, "state": "open", "updated_at": a.Issue.UpdatedAt}
		case "GET " + repo + "git/ref/heads/main", "GET " + repo + "git/ref/heads/" + branch:
			name := strings.TrimPrefix(r.URL.Path, repo+"git/ref/heads/")
			result = obj{"ref": "refs/heads/" + name, "object": obj{"type": "commit", "sha": refs[name]}}
		case "POST " + repo + "pulls":
			var draft struct {
				Body, Head, Base string
				Draft            bool
			}
			if json.NewDecoder(r.Body).Decode(&draft) != nil || draft.Head != branch || draft.Base != "main" || !draft.Draft || !strings.Contains(draft.Body, a.CandidateSHA) {
				return nil, errors.New("unexpected draft")
			}
			if creates.Add(1) == 1 {
				saved = draft.Body
				close(accepted)
				select {
				case <-interrupted:
				case <-ctx.Done():
				}
			}
			return nil, errors.New("simulated lost response")
		case "GET " + repo + "pulls":
			result = []any{}
			if saved != "" && r.URL.Query().Get("head") == "example:"+branch {
				result = []obj{{"number": 18, "body": saved, "state": "open", "draft": true,
					"user": obj{"type": "Bot", "login": "checkout-fixture[bot]"},
					"head": obj{"ref": branch, "sha": refs[branch], "repo": obj{"id": 99}},
					"base": obj{"ref": "main", "sha": refs["main"], "repo": obj{"id": 99}}}}
			}
		default:
			return nil, fmt.Errorf("unrecognized fixture request %s", r.URL.Path)
		}
		data, _ := json.Marshal(result)
		return &http.Response{StatusCode: status, Body: io.NopCloser(bytes.NewReader(data))}, nil
	})
	app, err := github.NewLoopbackFixture("fixture", in.Key, in.Origin)
	if err != nil {
		t.Fatal(err)
	}
	s := integration.Store{DB: db, App: app}
	approval := integration.DraftRequest{Version: int64(a.Version), PolicyVersion: 1, Candidate: a.CandidateSHA, Target: "main", Summary: "Repair shipping threshold"}
	for range 2 {
		d, err := s.RequestDraft(ctx, "personal", "p", a.ID, approval)
		if err != nil || d.Status != "queued" {
			t.Fatalf("duplicate draft approval: status=%q err=%v", d.Status, err)
		}
	}
	data, _ := json.Marshal(in)
	program, err := os.Executable()
	if err != nil {
		t.Fatal(err)
	}
	start := func() (*exec.Cmd, *bytes.Buffer) {
		buf := new(bytes.Buffer)
		cmd := exec.CommandContext(ctx, program, "-test.run=^TestCheckoutDraftWorker$", "-test.timeout=40s")
		cmd.Env = append(os.Environ(), "BUGSNITCH_CHECKOUT_CHILD=1")
		cmd.Stdin, cmd.Stdout, cmd.Stderr = bytes.NewReader(data), buf, buf
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		return cmd, buf
	}
	cmd, buf := start()
	done := make(chan error, 1)
	go func() { done <- cmd.Wait() }()
	select {
	case <-accepted:
		err = cmd.Process.Kill()
		close(interrupted)
		if ended := <-done; err != nil || ended == nil {
			t.Fatalf("worker interruption failed: %v %v", err, ended)
		}
	case err := <-done:
		t.Fatalf("worker returned before PR creation: %v %s", err, buf)
	}
	// Advance the reconciliation clock, preserving the original intent.
	query("UPDATE draft_pr_intents SET next_run=now() WHERE attempt_id=$1 AND status='reconciling'", a.ID)
	resumed, log := start()
	if err = resumed.Wait(); err != nil {
		t.Fatalf("resumed worker: %v %s", err, log)
	}
	drafts, err := s.Drafts(ctx, "personal")
	if err != nil || len(drafts) != 1 || drafts[0].Status != "created" || drafts[0].Number == nil || *drafts[0].Number != 18 || drafts[0].Candidate != a.CandidateSHA || creates.Load() != 1 {
		t.Fatalf("expected one reconciled draft, got %+v (%v), creates=%d", drafts, err, creates.Load())
	}
	t.Log("Worker killed after remote draft creation. Restart recovered exactly one PR for the reviewed candidate.")
	return *drafts[0].Number
}
