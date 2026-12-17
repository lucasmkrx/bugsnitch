// SPDX-License-Identifier: MPL-2.0
use super::{controls, projects, valid_key, valid_sha};
use crate::coord::{Db, Details, Error, Result};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use time::{OffsetDateTime, format_description::well_known::Rfc3339};

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Request {
    credential_hash: String,
    sync: Sync,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Sync {
    protocol: i64,
    #[serde(default)]
    metering: Vec<super::metering::Reading>,
    attempts: Option<Vec<Report>>,
    acks: Option<Vec<controls::Ack>>,
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Report {
    id: String,
    project_id: String,
    issue_number: i64,
    base_sha: String,
    #[serde(default)]
    candidate_sha: String,
    phase: String,
    state: String,
    version: i64,
    evidence: Option<Vec<Evidence>>,
    #[serde(default)]
    issue_updated_at: String,
    #[serde(default)]
    reason_code: String,
}

#[derive(Clone, Deserialize, Serialize, Default)]
#[serde(rename_all = "camelCase", deny_unknown_fields, default)]
struct Evidence {
    phase: String,
    #[serde(skip_serializing_if = "String::is_empty")]
    candidate_sha: String,
    changed_files: i64,
    important_findings: i64,
    minor_findings: i64,
    #[serde(skip_serializing_if = "Option::is_none")]
    duration_ms: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    exit_code: Option<i64>,
    #[serde(skip_serializing_if = "Option::is_none", deserialize_with = "non_null")]
    behavior_outcome: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none", deserialize_with = "non_null")]
    behavior_checks: Option<i64>,
}

// Older workers omit both fields. If provided, each must have its wire type.
fn non_null<'de, D: serde::Deserializer<'de>, T: Deserialize<'de>>(
    deserializer: D,
) -> std::result::Result<Option<T>, D::Error> {
    T::deserialize(deserializer).map(Some)
}

impl Evidence {
    // This describes a paired worker's result, never authority to publish.
    fn behavior_count(&self, candidate: &str, base: &str) -> Result<Option<i64>> {
        let (outcome, checks) = (self.behavior_outcome.as_deref(), self.behavior_checks);
        if outcome.is_none() && checks.is_none() {
            return Ok(None);
        }
        if self.phase == "validate"
            && !candidate.is_empty()
            && candidate != base
            && self.candidate_sha == candidate
            && self.changed_files == 0
            && self.important_findings == 0
            && self.minor_findings == 0
            && let Some(n @ 1..=32) = checks
            && match (outcome, self.exit_code) {
                (Some("passed"), Some(0)) => true,
                (Some("behavior_mismatch"), Some(code)) => (40..40 + n).contains(&code),
                _ => false,
            }
        {
            return Ok(Some(n));
        }
        Err(Error::bad("Invalid behavioral validation evidence"))
    }
}

impl Report {
    fn workflow_reason(&self) -> bool {
        matches!(
            self.reason_code.as_str(),
            "plan_review_required"
                | "owner_input_required"
                | "review_correction"
                | "recovered_candidate"
                | "owner_paused"
        )
    }

    fn validate(&self) -> Result<()> {
        if !self.issue_updated_at.is_empty()
            && (self.issue_updated_at.len() > 40
                || OffsetDateTime::parse(&self.issue_updated_at, &Rfc3339).is_err())
        {
            return Err(Error::bad("Invalid canonical issue revision"));
        }
        let has_candidate = !self.candidate_sha.is_empty();
        let valid_phase = match self.phase.as_str() {
            "plan" => !has_candidate,
            "implement" => true,
            "validate" | "review" | "wrap_up" => has_candidate,
            _ => false,
        };
        let valid_state = match self.state.as_str() {
            "completed" => self.phase == "wrap_up" && has_candidate,
            "running" | "waiting" | "failed" | "cancelled" => true,
            _ => false,
        };
        if !valid_key(&self.id)
            || self.issue_number < 1
            || self.version < 1
            || !valid_sha(&self.base_sha)
            || (has_candidate && !valid_sha(&self.candidate_sha))
            || !valid_state
            || !valid_phase
        {
            return Err(Error::bad("Invalid attempt metadata"));
        }
        if !(self.state == "waiting" && self.workflow_reason())
            && !matches!(
                self.reason_code.as_str(),
                "" | "sign_in_required"
                    | "allowance_exhausted"
                    | "model_unavailable"
                    | "provider_rate_limited"
                    | "provider_unavailable"
                    | "device_unauthorized"
                    | "authority_unreachable"
                    | "authority_stale"
                    | "control_pending"
                    | "local_capacity"
                    | "task_failed"
            )
        {
            return Err(Error::bad("Invalid attempt reason code"));
        }
        let evidence = self.evidence.as_deref().unwrap_or_default();
        if evidence.len() > 40 {
            return Err(Error::bad("Too many evidence records"));
        }
        // A correction can leave earlier checks for the rejected candidate.
        let mut candidate = self.candidate_sha.as_str();
        let mut checks = None;
        for stage in evidence {
            if !matches!(
                stage.phase.as_str(),
                "plan" | "implement" | "validate" | "review" | "wrap_up"
            ) || (!stage.candidate_sha.is_empty() && !valid_sha(&stage.candidate_sha))
                || stage.changed_files < 0
                || stage.important_findings < 0
                || stage.minor_findings < 0
                || stage
                    .duration_ms
                    .is_some_and(|ms| !(0..=86_400_000).contains(&ms))
            {
                return Err(Error::bad("Invalid stage evidence"));
            }
            if stage.phase == "implement" {
                candidate = &stage.candidate_sha;
            }
            if let Some(n) = stage.behavior_count(candidate, &self.base_sha)? {
                if !has_candidate || checks.is_some_and(|count| count != n) {
                    return Err(Error::bad("Inconsistent behavioral validation evidence"));
                }
                checks = Some(n);
            }
        }
        if checks.is_some() && candidate != self.candidate_sha {
            return Err(Error::bad("Inconsistent validation candidate"));
        }
        Ok(())
    }
}
pub(super) fn handle(db: &Db<'_>, input: Value) -> Result<Value> {
    let Request {
        credential_hash,
        sync,
    } = serde_json::from_value(input)?;
    let reports = sync.attempts.unwrap_or_default();
    let acks = sync.acks.unwrap_or_default();
    if sync.protocol != 1 || reports.len() > 64 || acks.len() > 64 || sync.metering.len() > 32 {
        return Err(Error::bad("Invalid device sync envelope"));
    }
    for report in &reports {
        report.validate()?;
    }
    let identity = db.optional("WITH prev AS MATERIALIZED (
        SELECT id,last_contact,diagnostics_since FROM devices WHERE token_hash=$1 AND NOT revoked FOR NO KEY UPDATE
        ), observed AS MATERIALIZED (SELECT *,clock_timestamp() AS contacted FROM prev)
        UPDATE devices d SET last_contact=o.contacted,diagnostics_since=coalesce(o.diagnostics_since,o.contacted)
        FROM observed o WHERE d.id=o.id RETURNING d.id,d.workspace_id,
        o.diagnostics_since IS NOT NULL AND o.contacted-o.last_contact>interval '2 minutes'",
        &[&credential_hash])?.ok_or_else(Error::denied)?;
    let device = identity.text(0)?;
    let workspace = identity.text(1)?;
    if identity.bool(2)? {
        db.event(
            workspace,
            "",
            "device.reconnected",
            device,
            ("device", device),
            Details {
                reason: "Authenticated sync resumed after more than two minutes without contact",
                ..Default::default()
            },
        )?;
    }
    // Publish late measurements and admit new turns in the same workspace lock order.
    if !sync.metering.is_empty() {
        db.one(
            "SELECT id FROM workspaces WHERE id=$1 FOR NO KEY UPDATE",
            &[workspace],
        )?;
    }
    let assigned = projects(db, workspace, device)?;
    for report in reports {
        if !assigned
            .iter()
            .any(|project| project["id"].as_str() == Some(&report.project_id))
        {
            return Err(Error::denied());
        }
        save_report(db, workspace, device, &report)?;
    }
    for reading in sync.metering {
        reading.record(db, workspace, device, &assigned)?;
    }
    if db
        .one("SELECT stopped FROM workspaces WHERE id=$1", &[workspace])?
        .bool(0)?
    {
        controls::ensure_stops(db, workspace, device)?;
    }
    let commands = controls::deliver(db, workspace, device, acks)?;
    Ok(
        json!({"workspaceId":workspace,"deviceId":device,"stageTimings":true,"workflowReasons":true,"turnMetering":true,"behaviorEvidence":true,"projects":assigned,"commands":commands}),
    )
}

fn save_report(db: &Db<'_>, workspace: &str, device: &str, a: &Report) -> Result<()> {
    let number = a.issue_number.to_string();
    let revision = a.version.to_string();
    if db
        .optional(
            "SELECT 1 FROM admission WHERE workspace_id=$1 AND attempt_id=$2 AND device_id=$3
        AND project_id=$4 AND issue_number=$5 AND base_sha=$6",
            &[
                workspace,
                &a.id,
                device,
                &a.project_id,
                &number,
                &a.base_sha,
            ],
        )?
        .is_none()
    {
        return Err(Error::denied());
    }

    // A reconciled snapshot can skip versions, but cannot move the issue,
    // machine, base or finished attempt. An older runner may supply the
    // issue revision later on an otherwise identical, already recorded report.
    // The same applies to a newly supported workflow reason after a server upgrade.
    // An older server may have received this revision before advertising
    // behaviorEvidence. Allow enrichment only from the exact legacy projection.
    let stages = a.evidence.as_deref().unwrap_or_default();
    let evidence = serde_json::to_string(stages)?;
    let legacy = if stages.iter().any(|stage| stage.behavior_outcome.is_some()) {
        let mut stripped = stages.to_vec();
        for stage in &mut stripped {
            stage.behavior_outcome = None;
            stage.behavior_checks = None;
        }
        serde_json::to_string(&stripped)?
    } else {
        String::new()
    };
    let workflow_reason = a.workflow_reason().to_string();
    let updated = db.exec("INSERT INTO attempt_reports
        (id,workspace_id,project_id,device_id,issue_number,base_sha,candidate_sha,phase,state,version,evidence,issue_updated_at,reason_code)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11::jsonb,$12,$13)
        ON CONFLICT (workspace_id,id) DO UPDATE SET reason_code=CASE
            WHEN attempt_reports.version=EXCLUDED.version AND EXCLUDED.reason_code='' THEN attempt_reports.reason_code
            ELSE EXCLUDED.reason_code END,
        issue_updated_at=coalesce(nullif(EXCLUDED.issue_updated_at,''),attempt_reports.issue_updated_at),
        evidence=EXCLUDED.evidence,candidate_sha=EXCLUDED.candidate_sha,phase=EXCLUDED.phase,state=EXCLUDED.state,
        version=EXCLUDED.version,updated_at=now()
        WHERE (attempt_reports.device_id,attempt_reports.project_id,attempt_reports.issue_number,attempt_reports.base_sha)
        = (EXCLUDED.device_id,EXCLUDED.project_id,EXCLUDED.issue_number,EXCLUDED.base_sha)
        AND (attempt_reports.issue_updated_at='' OR EXCLUDED.issue_updated_at='' OR attempt_reports.issue_updated_at=EXCLUDED.issue_updated_at)
        AND ((attempt_reports.version<EXCLUDED.version AND attempt_reports.state NOT IN ('completed','failed','cancelled')
        AND (EXCLUDED.phase<>'plan' OR attempt_reports.phase='plan') AND (EXCLUDED.candidate_sha<>'' OR attempt_reports.candidate_sha=''))
        OR (((attempt_reports.issue_updated_at='' AND EXCLUDED.issue_updated_at<>'')
             OR (attempt_reports.reason_code='' AND $14::bool)
             OR attempt_reports.evidence<>EXCLUDED.evidence)
        AND (attempt_reports.version,attempt_reports.state,attempt_reports.phase,attempt_reports.candidate_sha)
          = (EXCLUDED.version,EXCLUDED.state,EXCLUDED.phase,EXCLUDED.candidate_sha)
        AND (attempt_reports.evidence=EXCLUDED.evidence OR attempt_reports.evidence=nullif($15,'')::jsonb)
        AND (attempt_reports.reason_code=EXCLUDED.reason_code OR (attempt_reports.reason_code='' AND $14::bool)
            OR (EXCLUDED.reason_code='' AND attempt_reports.reason_code IN
                ('plan_review_required','owner_input_required','review_correction','recovered_candidate','owner_paused')))))",
        &[&a.id,workspace,&a.project_id,device,&number,&a.base_sha,&a.candidate_sha,&a.phase,&a.state,&revision,&evidence,&a.issue_updated_at,&a.reason_code,&workflow_reason,&legacy])?;
    if updated == 1 {
        let sha = if a.candidate_sha.is_empty() {
            &a.base_sha
        } else {
            &a.candidate_sha
        };
        db.event(
            workspace,
            &a.project_id,
            "attempt.reported",
            &a.id,
            ("device", device),
            Details {
                reason: "Owning device synchronized a journaled attempt",
                version: a.version,
                evidence: sha,
                ..Default::default()
            },
        )?;
    } else {
        let permitted = db.one("SELECT (device_id,project_id,issue_number,base_sha)=($3,$4,$5::int,$6)
            AND (version>$7::bigint OR (version=$7 AND candidate_sha=$8 AND phase=$9 AND state=$10
            AND (evidence=$11::jsonb OR $11::jsonb=(SELECT jsonb_agg(stage-'behaviorOutcome'-'behaviorChecks' ORDER BY pos)
                FROM jsonb_array_elements(evidence) WITH ORDINALITY AS items(stage,pos)))
            AND (reason_code=$13 OR ($13='' AND reason_code IN
                ('plan_review_required','owner_input_required','review_correction','recovered_candidate','owner_paused')))
            AND ($12='' OR issue_updated_at=$12))) FROM attempt_reports WHERE workspace_id=$1 AND id=$2",
            &[workspace,&a.id,device,&a.project_id,&number,&a.base_sha,&revision,&a.candidate_sha,&a.phase,&a.state,&evidence,&a.issue_updated_at,&a.reason_code])?.bool(0)?;
        if !permitted {
            return Err(Error::conflict(
                "Attempt identity or version conflicts with the stored report",
            ));
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn accepts(stages: Value) -> bool {
        serde_json::from_value::<Report>(json!({
            "id":"worker_run","projectId":"selected","issueNumber":1,"version":1,
            "phase":"validate","state":"running","baseSha":"a".repeat(40),
            "candidateSha":"c".repeat(40),"evidence":stages,
        }))
        .is_ok_and(|report| report.validate().is_ok())
    }

    #[test]
    fn behavior_fields_are_optional_but_strictly_paired() {
        let candidate = "c".repeat(40);
        let legacy = json!({"phase":"validate","candidateSha":candidate,"exitCode":0});
        assert!(accepts(json!([legacy])));
        let stage: Evidence = serde_json::from_value(legacy.clone()).unwrap();
        let wire = serde_json::to_value(stage).unwrap();
        assert!(wire.get("behaviorOutcome").is_none() && wire.get("behaviorChecks").is_none());

        let mut pass = legacy;
        pass["behaviorOutcome"] = json!("passed");
        assert!(!accepts(json!([pass])));
        pass["behaviorChecks"] = json!(1);
        assert!(accepts(json!([pass])));
        for (field, value) in [
            ("behaviorChecks", json!(0)),
            ("behaviorChecks", json!(33)),
            ("behaviorChecks", json!(1.5)),
            ("behaviorOutcome", json!("unknown")),
            ("behaviorOutcome", Value::Null),
            ("exitCode", Value::Null),
            ("exitCode", json!(40)),
            ("phase", json!("review")),
            ("candidateSha", json!("")),
            ("candidateSha", json!("b".repeat(40))),
            ("importantFindings", json!(1)),
            ("changedFiles", json!(1)),
            ("checkName", json!("private")),
        ] {
            let mut invalid = pass.clone();
            invalid[field] = value;
            assert!(!accepts(json!([invalid])), "{invalid}");
        }
        pass.as_object_mut().unwrap().remove("behaviorOutcome");
        assert!(!accepts(json!([pass])));
    }

    #[test]
    fn corrected_candidates_retain_their_own_bounded_results() {
        let first = "b".repeat(40);
        let second = "c".repeat(40);
        let mut stages = json!([
            {"phase":"implement","candidateSha":first},
            {"phase":"validate","candidateSha":first,"behaviorOutcome":"behavior_mismatch","behaviorChecks":32,"exitCode":71},
            {"phase":"implement","candidateSha":second},
            {"phase":"validate","candidateSha":second,"behaviorOutcome":"passed","behaviorChecks":32,"exitCode":0},
        ]);
        assert!(accepts(stages.clone()));
        for code in [0, 39, 72] {
            stages[1]["exitCode"] = json!(code);
            assert!(!accepts(stages.clone()));
        }
        stages[1]["exitCode"] = json!(40);
        assert!(accepts(stages.clone()));
        stages[1]["candidateSha"] = json!(second);
        assert!(!accepts(stages.clone()));
        stages[1]["candidateSha"] = json!(first);
        stages[3]["behaviorChecks"] = json!(31);
        assert!(!accepts(stages));
    }
}
