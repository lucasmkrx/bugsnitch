-- An order is normally created while its PRs are open. Integrated monitors
-- arrive after merge. Retirements cannot silently turn an order into a manual one.
CREATE INDEX deployment_monitors_pull ON deployment_monitors(workspace_id,project_id,pull_number,environment)
    WHERE pull_number IS NOT NULL;
CREATE TABLE release_stage_monitors (
    workspace_id text NOT NULL, release_id text NOT NULL, position integer NOT NULL,
    monitor_id text NOT NULL REFERENCES deployment_monitors(id),
    PRIMARY KEY (workspace_id,release_id,position,monitor_id),
    FOREIGN KEY (workspace_id,release_id,position) REFERENCES release_stages
);
CREATE INDEX release_stage_monitors_monitor ON release_stage_monitors(monitor_id);

CREATE VIEW release_monitor_matches AS
SELECT s.workspace_id,s.release_id,s.position,m.id AS monitor_id,m.active,m.created_at>=r.created_at AS registered_later
FROM release_stages s JOIN release_plans r ON (r.workspace_id,r.id)=(s.workspace_id,s.release_id)
JOIN deployment_monitors m ON (m.workspace_id,m.project_id,m.pull_number,m.environment)=
    (s.workspace_id,s.project_id,s.pull_number,r.environment)
WHERE r.cancelled_at IS NULL;

INSERT INTO release_stage_monitors
SELECT workspace_id,release_id,position,monitor_id FROM release_monitor_matches WHERE active OR registered_later;

CREATE FUNCTION bind_release_monitor() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF TG_TABLE_NAME='release_stages' THEN
        INSERT INTO release_stage_monitors SELECT workspace_id,release_id,position,monitor_id
        FROM release_monitor_matches WHERE active AND (workspace_id,release_id,position)=(NEW.workspace_id,NEW.release_id,NEW.position);
    ELSE
        INSERT INTO release_stage_monitors SELECT workspace_id,release_id,position,monitor_id
        FROM release_monitor_matches WHERE active AND monitor_id=NEW.id;
    END IF;
    RETURN NULL;
END $$;
CREATE TRIGGER stage_monitors AFTER INSERT ON release_stages FOR EACH ROW EXECUTE FUNCTION bind_release_monitor();
CREATE TRIGGER monitor_stages AFTER INSERT ON deployment_monitors FOR EACH ROW WHEN (NEW.pull_number IS NOT NULL)
    EXECUTE FUNCTION bind_release_monitor();

CREATE VIEW required_pull_monitors AS
SELECT m.* FROM deployment_monitors m
WHERE m.pull_number IS NOT NULL AND (m.active OR EXISTS (
    SELECT FROM release_stage_monitors b JOIN release_plans r ON (r.workspace_id,r.id)=(b.workspace_id,b.release_id)
    WHERE b.monitor_id=m.id AND r.cancelled_at IS NULL));

-- The gate and the release projection use the same provider ordering. Select
-- the latest result first, then test success, so stale green evidence cannot win.
CREATE FUNCTION activation_current(mon text, cmd text, status bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT succeeded AND status_id=status FROM deployment_activation_states
        WHERE monitor_id=mon AND deployment_id=split_part(cmd,'-',3)::bigint
        ORDER BY effective_at DESC,status_id DESC LIMIT 1),false)
$$;
CREATE FUNCTION fix_check_current(mon text, run bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT positive AND NOT disputed AND run_id=run FROM deployment_fix_checks
        WHERE monitor_id=mon ORDER BY completed_at DESC,run_id DESC LIMIT 1),false)
$$;
CREATE FUNCTION behavior_check_current(mon text, run bigint, cmd text, artifact text, deployed timestamptz)
RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT coalesce((SELECT positive AND NOT inconclusive AND NOT disputed AND run_id=run
        FROM deployment_monitor_checks WHERE monitor_id=mon AND deployment_key=cmd AND build=artifact AND started_at>=deployed
        ORDER BY completed_at DESC,run_id DESC LIMIT 1),false)
$$;

-- An owner fix applies across environments. A provider fix check is tied to
-- one monitor. A green production check cannot supersede the staging check.
CREATE FUNCTION fix_in_environment(mon text, env text) RETURNS boolean LANGUAGE sql STABLE AS $$
    SELECT mon IS NULL OR env='' OR EXISTS(SELECT FROM deployment_monitors WHERE id=mon AND environment=env)
$$;

-- NULL means required evidence is missing or no longer valid. Only an
-- unmonitored target can use an empty (manual) receipt. Keep the latest
-- observation even when it came from a different monitor or an owner.
CREATE FUNCTION verified_handover_deployments(ws text, proj text, pr bigint, sha text, env text, artifact text)
RETURNS jsonb LANGUAGE sql STABLE AS $$
    SELECT CASE WHEN count(*)=0 THEN '{}'::jsonb
        WHEN bool_and((
            m.active AND m.candidate=sha AND g.active AND NOT p.paused AND NOT w.stopped
            AND EXISTS(SELECT FROM current_monitor_pull_subjects s WHERE s.id=m.id)
            AND f.monitor_id=m.id AND f.candidate=sha AND fix_check_current(m.id,f.provider_order)
            AND d.monitor_id=m.id AND d.candidate=sha AND d.build=artifact
            AND activation_current(m.id,d.command_key,d.provider_order)
            AND v.monitor_id=m.id AND v.candidate=sha AND v.build=artifact AND v.positive
            AND behavior_check_current(m.id,v.provider_order,d.command_key,d.build,d.effective_at)
            AND ((d.monitor_seconds=0 AND d.minimum_exposures=0) OR
                (v.coverage AND v.effective_at>=d.effective_at+d.monitor_seconds*interval '1 second'
                AND now()>=d.effective_at+d.monitor_seconds*interval '1 second'
                AND (d.minimum_exposures=0 OR v.exposures>=d.minimum_exposures)))
            AND NOT EXISTS(SELECT FROM incident_inbox b
                WHERE (b.workspace_id,b.project_id,b.source,b.group_key)=(ws,proj,i.source,i.group_key)
                AND b.seen_at>=d.effective_at AND b.environment IN ('',env) AND b.release IN ('',artifact))
            AND NOT EXISTS(SELECT FROM deployment_holds h JOIN deployment_monitors x ON x.id=h.monitor_id
                WHERE (x.workspace_id,x.project_id,x.environment)=(ws,proj,env) AND h.cleared_at IS NULL)
        ) IS TRUE) THEN jsonb_object_agg(m.id,d.command_key) END
    FROM required_pull_monitors m
    JOIN incidents i ON i.id=m.incident_id
    JOIN github_mappings g ON (g.workspace_id,g.project_id,g.installation_id,g.repository_id)=(ws,proj,m.installation_id,m.repository_id)
    JOIN projects p ON (p.workspace_id,p.id)=(ws,proj) JOIN workspaces w ON w.id=ws
    LEFT JOIN LATERAL (SELECT monitor_id,candidate,provider_order FROM incident_evidence
        WHERE incident_id=m.incident_id AND kind='fix' AND environment='' AND fix_in_environment(monitor_id,env)
        ORDER BY effective_at DESC,provider_order DESC,received_at DESC,command_key DESC LIMIT 1) f ON true
    LEFT JOIN LATERAL (SELECT * FROM incident_evidence
        WHERE incident_id=m.incident_id AND kind='deployment' AND environment=env
        ORDER BY effective_at DESC,provider_order DESC,received_at DESC,command_key DESC LIMIT 1) d ON true
    LEFT JOIN LATERAL (SELECT * FROM incident_evidence
        WHERE incident_id=m.incident_id AND kind='validation' AND environment=env AND deployment_key=d.command_key
        ORDER BY effective_at DESC,provider_order DESC,received_at DESC,command_key DESC LIMIT 1) v ON true
    WHERE (m.workspace_id,m.project_id,m.pull_number,m.environment)=(ws,proj,pr,env)
$$;

CREATE VIEW current_pull_handovers AS
SELECT h.* FROM pull_handovers h JOIN pull_observations o
    ON (o.workspace_id,o.project_id,o.number)=(h.workspace_id,h.project_id,h.pull_number)
WHERE o.snapshot->>'state'='MERGED' AND o.snapshot->>'mergedSha'=h.merged_sha AND o.snapshot->>'target'=h.target
    AND h.monitor_deployments=verified_handover_deployments(h.workspace_id,h.project_id,h.pull_number,h.merged_sha,h.environment,h.build);

CREATE OR REPLACE VIEW release_stage_status AS
SELECT s.*,r.environment,r.cancelled_at,
 CASE WHEN (s.head,s.target) IS DISTINCT FROM (o.snapshot->>'head',o.snapshot->>'target') THEN 'changed'
 WHEN o.snapshot->>'state'='CLOSED' THEN 'closed'
 WHEN EXISTS (SELECT FROM deployment_holds h JOIN deployment_monitors m ON m.id=h.monitor_id
   WHERE (m.workspace_id,m.project_id,m.environment)=(s.workspace_id,s.project_id,r.environment)
   AND h.cleared_at IS NULL) THEN 'deployment_held'
 WHEN o.snapshot->>'state'='MERGED' AND EXISTS(SELECT FROM current_pull_handovers h WHERE
   (h.workspace_id,h.project_id,h.pull_number,h.environment)=(s.workspace_id,s.project_id,s.pull_number,r.environment))
   THEN 'handed_over'
 WHEN o.snapshot->>'state'='MERGED' THEN 'awaiting_handover' ELSE 'pending_merge' END AS status
FROM release_stages s JOIN release_plans r ON (s.workspace_id,s.release_id)=(r.workspace_id,r.id)
JOIN pull_observations o ON (s.workspace_id,s.project_id,s.pull_number)=(o.workspace_id,o.project_id,o.number);

-- Work and GitHub Projects span environments. Every required target needs
-- a current handover. Manual-only tickets still need one matching receipt.
CREATE FUNCTION pull_delivery_complete(ws text, proj text, pr bigint) RETURNS boolean LANGUAGE sql STABLE AS $$
    WITH handed AS MATERIALIZED (
        SELECT environment FROM current_pull_handovers
        WHERE (workspace_id,project_id,pull_number)=(ws,proj,pr)
    )
    SELECT EXISTS(SELECT FROM handed)
        AND NOT EXISTS(SELECT FROM required_pull_monitors m
            WHERE (m.workspace_id,m.project_id,m.pull_number)=(ws,proj,pr)
            AND NOT EXISTS(SELECT FROM handed WHERE environment=m.environment))
        AND NOT EXISTS(SELECT FROM release_stage_status s
            WHERE (s.workspace_id,s.project_id,s.pull_number)=(ws,proj,pr)
            AND s.cancelled_at IS NULL AND s.status<>'handed_over')
$$;

CREATE OR REPLACE VIEW attempt_progression AS
SELECT x.workspace_id,x.project_id,x.device_id,x.id,x.version,
    x.action || CASE
        WHEN x.action->>'kind' IN ('wait_deployment','finished') THEN
            CASE WHEN pull_delivery_complete(x.workspace_id,x.project_id,(x.action->'pull'->>'number')::bigint)
                THEN jsonb_build_object('kind','finished','disposition','finish','reason','Current deployment handover recorded.')
                ELSE jsonb_build_object('kind','wait_deployment','disposition','wait','reason','Waiting for current evidence and handover on every required target.')
            END
        WHEN x.action->>'kind'='owner_input' AND q.kind='owner_question' THEN
            jsonb_strip_nulls(jsonb_build_object('decisionKind',q.kind,'question',q.subject->>'question',
                'approver',q.recipient,'expiresAt',q.expires_at,'answer',q.answer))
        WHEN x.action->>'kind'='review_plan' AND q.kind='implementation_plan' AND q.subject ? 'planSummary'
            THEN jsonb_build_object('planSummary',q.subject->>'planSummary')
        ELSE '{}'::jsonb END AS action
FROM attempt_progression_core x
LEFT JOIN ticket_decisions q ON (q.workspace_id,q.attempt_id,q.attempt_version)=(x.workspace_id,x.id,x.version)
    AND ((q.kind='owner_question' AND x.action->>'kind'='owner_input') OR
         (q.kind='implementation_plan' AND x.action->>'kind'='review_plan'))
    AND q.expires_at>now()
    AND EXISTS(SELECT 1 FROM projects p WHERE (p.workspace_id,p.id,p.policy_version)=(x.workspace_id,x.project_id,q.subject_policy))
    AND q.plan_id=(SELECT v.id FROM plan_versions v WHERE (v.workspace_id,v.project_id)=(x.workspace_id,x.project_id)
        AND v.approved_at IS NOT NULL ORDER BY v.version DESC LIMIT 1);

-- Save the pull that caused the transition, not a permanent claim of success.
-- A new pickup clears it. The updatable view reconciles changes to the verdict
-- even if a webhook invalidates evidence after GitHub has acknowledged Done.
ALTER TABLE github_project_status RENAME TO github_project_status_intents;
ALTER TABLE github_project_status_intents ADD COLUMN handover_pull bigint,
    ADD COLUMN handover_sha text, ADD COLUMN handover_target text;
UPDATE github_project_status_intents b SET (handover_pull,handover_sha,handover_target)=(
    SELECT h.pull_number,h.merged_sha,h.target FROM pull_handovers h JOIN pull_observations o
        ON (o.workspace_id,o.project_id,o.number)=(h.workspace_id,h.project_id,h.pull_number)
    WHERE (o.workspace_id,o.project_id,o.issue_number)=(b.workspace_id,b.project_id,b.number)
        AND o.snapshot->>'mergedSha'=h.merged_sha AND o.snapshot->>'target'=h.target
    ORDER BY h.recorded_at DESC,h.pull_number DESC LIMIT 1
) WHERE desired='done';

CREATE VIEW github_project_status AS
SELECT workspace_id,project_id,number,
    CASE WHEN desired='done' AND EXISTS(
        SELECT FROM pull_observations o
        WHERE (o.workspace_id,o.project_id,o.number,o.issue_number)=(b.workspace_id,b.project_id,b.handover_pull,b.number)
          AND o.snapshot->>'mergedSha'=b.handover_sha AND o.snapshot->>'target'=b.handover_target
    ) AND pull_delivery_complete(workspace_id,project_id,handover_pull)
        THEN 'done' ELSE 'active' END AS desired,
    applied,failures,next_run,reason
FROM github_project_status_intents b;

CREATE OR REPLACE FUNCTION queue_project_status() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE ticket bigint; source_id bigint; stage text; handover bigint; sha text; destination text;
BEGIN
    IF TG_TABLE_NAME='worker_starts' THEN
        ticket := NEW.issue_number;
        source_id := NEW.github_id;
        stage := 'active';
    ELSE
        SELECT issue_number INTO ticket FROM pull_observations
          WHERE (workspace_id,project_id,number)=(NEW.workspace_id,NEW.project_id,NEW.pull_number)
            AND version=NEW.inspection_version
            AND snapshot->>'state'='MERGED' AND snapshot->>'mergedSha'=NEW.merged_sha AND snapshot->>'target'=NEW.target;
        stage := 'done';
        handover := NEW.pull_number;
        sha := NEW.merged_sha;
        destination := NEW.target;
    END IF;
    INSERT INTO github_project_status_intents AS b(workspace_id,project_id,number,desired,handover_pull,handover_sha,handover_target)
        SELECT workspace_id,project_id,number,stage,handover,sha,destination FROM github_project_tickets
        WHERE (workspace_id,project_id,number)=(NEW.workspace_id,NEW.project_id,ticket)
          AND (source_id IS NULL OR github_id=source_id)
        ON CONFLICT(workspace_id,project_id,number) DO UPDATE SET desired=excluded.desired,
            handover_pull=excluded.handover_pull,handover_sha=excluded.handover_sha,handover_target=excluded.handover_target,
            failures=0,reason='',next_run=now()
        WHERE (b.desired,b.handover_pull,b.handover_sha,b.handover_target)
            IS DISTINCT FROM (excluded.desired,excluded.handover_pull,excluded.handover_sha,excluded.handover_target);
    RETURN NULL;
END $$;
