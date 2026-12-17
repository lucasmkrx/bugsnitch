// SPDX-License-Identifier: MPL-2.0
package device

import (
	"bytes"
	"encoding/json"
	"io"
	"net/http"
	"path/filepath"
	"strings"
	"testing"

	"github.com/lucasmkrx/bugsnitch/internal/journalbridge"
	"github.com/lucasmkrx/bugsnitch/internal/protocol"
)

func TestSyncBehaviorEvidenceCapability(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("BUGSNITCH_HOME", dir)
	enrollment := protocol.Enrollment{Workspace: "one", DeviceID: "paired", Projects: []protocol.Project{{ID: "selected", Repository: "owner/project"}}}
	if err := save(profile{Credential: "example", Server: "http://localhost", Enrollment: enrollment}, true); err != nil {
		t.Fatal(err)
	}
	if _, err := journal("INSERT INTO mappings VALUES('selected','/selected');"); err != nil {
		t.Fatal(err)
	}
	insertSyncAttempt(t, dir, "one", "owner/project", 1, "paired", 1)
	candidate := strings.Repeat("c", 40)
	code := 40
	receipt := protocol.StageEvidence{Phase: "validate", CandidateSHA: candidate, ExitCode: &code, BehaviorOutcome: "behavior_mismatch", BehaviorChecks: 2}
	untrusted := receipt
	untrusted.BehaviorOutcome = "private-diagnostic"
	stages, err := json.Marshal([]protocol.StageEvidence{receipt, untrusted})
	if err != nil {
		t.Fatal(err)
	}
	if _, err = journalbridge.Query(t.Context(), filepath.Join(dir, "runner.sqlite"),
		"UPDATE journal_attempts SET data=json_set(data, '$.candidateSha',"+sqlValue(candidate)+", '$.evidence',json("+sqlValue(string(stages))+"));"); err != nil {
		t.Fatal(err)
	}
	previous := http.DefaultTransport
	t.Cleanup(func() { http.DefaultTransport = previous })
	for _, supported := range []bool{false, true} {
		enrollment.BehaviorEvidence = supported
		answer, err := json.Marshal(enrollment)
		if err != nil {
			t.Fatal(err)
		}
		sent := false
		http.DefaultTransport = requestRoute(func(r *http.Request) (*http.Response, error) {
			body, err := io.ReadAll(r.Body)
			if err != nil {
				return nil, err
			}
			if bytes.Contains(body, []byte("private-diagnostic")) || !supported && bytes.Contains(body, []byte("behavior")) {
				t.Errorf("unexpected data in sync request: %s", body)
			}
			var input protocol.Sync
			if err := json.Unmarshal(body, &input); err != nil {
				return nil, err
			}
			if len(input.Attempts) == 1 {
				sent = true
				e := input.Attempts[0].Evidence
				if len(e) != 2 || e[1].BehaviorChecks != 0 || supported && (e[0].BehaviorOutcome != "behavior_mismatch" || e[0].BehaviorChecks != 2) {
					t.Errorf("incorrect check metadata: %+v", e)
				}
			}
			return &http.Response{StatusCode: 200, Body: io.NopCloser(bytes.NewReader(answer))}, nil
		})
		if err := syncOnce(t.Context()); err != nil || !sent {
			t.Fatal("missing sync", err)
		}
	}
}

func TestSyncRequiresMappingWorkspaceAndAcknowledgedDevice(t *testing.T) {
	dir := t.TempDir()
	t.Setenv("BUGSNITCH_HOME", dir)
	enrollment := protocol.Enrollment{Workspace: "one", DeviceID: "this-device", Projects: []protocol.Project{{ID: "selected", Repository: "OWNER/project"}, {ID: "unmapped", Repository: "owner/unmapped"}}}
	if err := save(profile{Credential: "example", Server: "http://localhost", Enrollment: enrollment}, true); err != nil {
		t.Fatal(err)
	}
	if _, err := journal("INSERT INTO mappings VALUES('selected','/selected'),('unassigned','/unassigned');"); err != nil {
		t.Fatal(err)
	}
	want := insertSyncAttempt(t, dir, "one", "owner/project", 1, "this-device", 1)
	insertSyncAttempt(t, dir, "one", "owner/project", 2, "another-device", 1)
	insertSyncAttempt(t, dir, "one", "owner/project", 3, "this-device", 0)
	insertSyncAttempt(t, dir, "one", "owner/project", 4, "", 0)
	insertSyncAttempt(t, dir, "two", "owner/project", 5, "this-device", 1)
	insertSyncAttempt(t, dir, "one", "owner/unmapped", 6, "this-device", 1)
	insertSyncAttempt(t, dir, "one", "owner/unassigned", 7, "this-device", 1)
	previous := http.DefaultTransport
	t.Cleanup(func() { http.DefaultTransport = previous })
	answer, err := json.Marshal(enrollment)
	if err != nil {
		t.Fatal(err)
	}
	var reported []protocol.Attempt
	http.DefaultTransport = requestRoute(func(r *http.Request) (*http.Response, error) {
		var input protocol.Sync
		if err := json.NewDecoder(r.Body).Decode(&input); err != nil {
			return nil, err
		}
		reported = append(reported, input.Attempts...)
		return &http.Response{StatusCode: 200, Body: io.NopCloser(bytes.NewReader(answer))}, nil
	})
	if err := syncOnce(t.Context()); err != nil {
		t.Fatal(err)
	}
	if len(reported) != 1 || reported[0].ID != want || reported[0].ProjectID != "selected" {
		t.Fatalf("unexpected sync projection: %+v", reported)
	}
	if _, err := loadSyncAuthority(t.Context(), protocol.Enrollment{Workspace: "one", DeviceID: "another-device"}); err == nil {
		t.Fatal("read another device's authority under the current enrollment")
	}
	for _, scope := range []protocol.Enrollment{{Workspace: "two", DeviceID: enrollment.DeviceID}, {Workspace: enrollment.Workspace, DeviceID: "other"}} {
		reported = nil
		answer, err = json.Marshal(scope)
		if err != nil {
			t.Fatal(err)
		}
		if err := syncOnce(t.Context()); err == nil || len(reported) != 0 {
			t.Fatal("sync accepted a different device or workspace", err, reported)
		}
	}
}
