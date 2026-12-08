-- 伏镜 FUJING MVP, PostgreSQL 16. Apply once to an empty application database.
BEGIN;
CREATE SCHEMA core;
CREATE SCHEMA lab;

CREATE TABLE core.lab_setting (
    tenant_id uuid PRIMARY KEY,
    enabled boolean NOT NULL DEFAULT false,
    revision integer NOT NULL DEFAULT 0 CHECK (revision >= 0),
    cleanup text NOT NULL DEFAULT 'idle' CHECK (cleanup IN ('idle', 'draining')),
    CHECK (NOT enabled OR cleanup = 'idle')
);

CREATE TABLE lab.run (
    tenant_id uuid NOT NULL REFERENCES core.lab_setting,
    run_id uuid NOT NULL,
    instance_id uuid NOT NULL,
    idempotency_key uuid NOT NULL,
    request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
    setting_revision integer NOT NULL,
    scenario text NOT NULL,
    adapter text NOT NULL,
    adapter_version text NOT NULL,
    status text NOT NULL CHECK (status IN ('queued', 'running', 'stopping', 'stopped', 'completed', 'failed')),
    PRIMARY KEY (tenant_id, run_id),
    UNIQUE (tenant_id, instance_id),
    UNIQUE (tenant_id, idempotency_key)
);

CREATE TABLE core.session (
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    sensor_id uuid NOT NULL,
    mode text NOT NULL CHECK (mode IN ('wild', 'lab_observation')),
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, session_id)
);

-- Lab-only join for labelled training. Model-serving roles never receive this table.
CREATE TABLE lab.run_session (
    tenant_id uuid NOT NULL,
    run_id uuid NOT NULL,
    session_id uuid NOT NULL,
    PRIMARY KEY (tenant_id, session_id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES lab.run,
    FOREIGN KEY (tenant_id, session_id) REFERENCES core.session
);

CREATE TABLE core.event (
    tenant_id uuid NOT NULL,
    event_id uuid NOT NULL,
    session_id uuid NOT NULL,
    seq integer NOT NULL CHECK (seq > 0),
    observed_at timestamptz NOT NULL,
    received_at timestamptz NOT NULL DEFAULT now(),
    commit_no bigint NOT NULL CHECK (commit_no > 0),
    kind text NOT NULL,
    token_ref uuid,
    body jsonb NOT NULL,
    request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
    PRIMARY KEY (tenant_id, event_id),
    UNIQUE (tenant_id, session_id, seq),
    UNIQUE (tenant_id, session_id, commit_no),
    FOREIGN KEY (tenant_id, session_id) REFERENCES core.session,
    CHECK ((kind IN ('token_issued', 'token_seen')) = (token_ref IS NOT NULL))
);
CREATE INDEX event_token ON core.event (tenant_id, token_ref) WHERE token_ref IS NOT NULL;

CREATE TABLE lab.snapshot (
    tenant_id uuid NOT NULL,
    run_id uuid NOT NULL,
    event_id uuid NOT NULL,
    process_ref uuid NOT NULL,
    observed_at timestamptz NOT NULL,
    body jsonb NOT NULL,
    request_hash bytea NOT NULL CHECK (octet_length(request_hash) = 32),
    env_fingerprint char(64) NOT NULL CHECK (env_fingerprint ~ '^[0-9a-f]{64}$'),
    PRIMARY KEY (tenant_id, run_id, event_id),
    FOREIGN KEY (tenant_id, run_id) REFERENCES lab.run
);

CREATE TABLE core.token (
    tenant_id uuid NOT NULL,
    token_ref uuid NOT NULL,
    issued_event uuid NOT NULL,
    valid_until timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, token_ref),
    FOREIGN KEY (tenant_id, issued_event) REFERENCES core.event
);

CREATE TABLE core.link (
    tenant_id uuid NOT NULL,
    left_session uuid NOT NULL,
    right_session uuid NOT NULL,
    token_ref uuid NOT NULL,
    issued_event uuid NOT NULL,
    seen_event uuid NOT NULL,
    status text NOT NULL DEFAULT 'candidate' CHECK (status IN ('candidate','reviewed','dismissed')),
    PRIMARY KEY (tenant_id, left_session, right_session, token_ref),
    FOREIGN KEY (tenant_id, left_session) REFERENCES core.session,
    FOREIGN KEY (tenant_id, right_session) REFERENCES core.session,
    FOREIGN KEY (tenant_id, token_ref) REFERENCES core.token,
    FOREIGN KEY (tenant_id, issued_event) REFERENCES core.event,
    FOREIGN KEY (tenant_id, seen_event) REFERENCES core.event,
    CHECK (left_session < right_session AND issued_event <> seen_event)
);
CREATE INDEX link_by_right_session ON core.link (tenant_id, right_session);

CREATE TABLE core.assessment (
    tenant_id uuid NOT NULL,
    session_id uuid NOT NULL,
    revision bigint NOT NULL,
    subject text NOT NULL CHECK (subject IN ('unknown','human','automation','suspected_agent')),
    classification text NOT NULL CHECK (classification IN ('insufficient','unknown_framework','matched')),
    candidate_framework text,
    confidence double precision CHECK (confidence BETWEEN 0 AND 1),
    model_version text,
    evidence_ids uuid[] NOT NULL DEFAULT '{}',
    PRIMARY KEY (tenant_id, session_id, revision),
    FOREIGN KEY (tenant_id, session_id) REFERENCES core.session,
    CHECK ((classification = 'matched') = (candidate_framework IS NOT NULL)),
    CHECK (classification <> 'matched' OR (model_version IS NOT NULL AND confidence IS NOT NULL))
);

CREATE TABLE core.decision (
    tenant_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    session_id uuid NOT NULL,
    recommended text NOT NULL CHECK (recommended IN ('observe','rate_limit_session','isolate_session')),
    ttl_seconds integer NOT NULL CHECK (ttl_seconds BETWEEN 0 AND 3600),
    policy_version text NOT NULL,
    reason text NOT NULL,
    evidence_ids uuid[] NOT NULL,
    valid_until timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, decision_id),
    FOREIGN KEY (tenant_id, session_id) REFERENCES core.session,
    CHECK ((recommended = 'observe') = (ttl_seconds = 0))
);

CREATE TABLE core.action (
    tenant_id uuid NOT NULL,
    action_id uuid NOT NULL,
    decision_id uuid NOT NULL,
    state text NOT NULL CHECK (state IN ('pending','active','revoking','revoked','expired','failed')),
    revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    expires_at timestamptz NOT NULL,
    PRIMARY KEY (tenant_id, action_id),
    UNIQUE (tenant_id, decision_id),
    FOREIGN KEY (tenant_id, decision_id) REFERENCES core.decision
);

-- kind + payload identify desired work. Consumers acknowledge only after durable effects.
CREATE TABLE core.outbox (
    message_id uuid PRIMARY KEY,
    tenant_id uuid NOT NULL,
    kind text NOT NULL,
    dedup_key text NOT NULL,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    sent_at timestamptz,
    UNIQUE (tenant_id, kind, dedup_key)
);
CREATE INDEX outbox_unsent ON core.outbox (created_at) WHERE sent_at IS NULL;

CREATE TABLE core.audit (
    audit_id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    tenant_id uuid NOT NULL,
    principal text NOT NULL,
    operation text NOT NULL,
    resource_id uuid NOT NULL,
    request_id uuid NOT NULL,
    change jsonb NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now()
);

-- Invoke inside the SAME transaction as every new lab run, lab observation,
-- snapshot or dispatch lease. A settings update waits for earlier admitted writes.
CREATE FUNCTION core.require_lab(p_tenant uuid) RETURNS integer
LANGUAGE plpgsql AS $$
DECLARE
    cfg core.lab_setting;
BEGIN
    SELECT * INTO cfg FROM core.lab_setting WHERE tenant_id = p_tenant FOR SHARE;
    IF NOT FOUND OR NOT cfg.enabled THEN
        RAISE EXCEPTION 'LAB_DISABLED' USING ERRCODE = 'P4003';
    END IF;
    RETURN cfg.revision;
END;
$$;

CREATE FUNCTION core.set_lab_enabled(
    p_tenant uuid, p_enabled boolean, p_expected_revision integer,
    p_principal text, p_request_id uuid
) RETURNS core.lab_setting
LANGUAGE plpgsql AS $$
DECLARE
    cfg core.lab_setting;
    has_work boolean := false;
BEGIN
    INSERT INTO core.lab_setting (tenant_id) VALUES (p_tenant) ON CONFLICT DO NOTHING;
    SELECT * INTO STRICT cfg FROM core.lab_setting WHERE tenant_id = p_tenant FOR UPDATE;
    IF cfg.revision <> p_expected_revision THEN
        RAISE EXCEPTION 'STALE_REVISION' USING ERRCODE = 'P4009';
    END IF;
    IF cfg.enabled = p_enabled THEN
        RETURN cfg;
    END IF;
    IF p_enabled AND cfg.cleanup = 'draining' THEN
        RAISE EXCEPTION 'LAB_DRAINING' USING ERRCODE = 'P4010';
    END IF;
    IF NOT p_enabled THEN
        UPDATE lab.run SET status = 'stopping'
        WHERE tenant_id = p_tenant AND status IN ('queued','running','stopping');
        has_work := FOUND;
    END IF;
    UPDATE core.lab_setting SET enabled = p_enabled, revision = revision + 1,
        cleanup = CASE WHEN has_work THEN 'draining' ELSE 'idle' END
    WHERE tenant_id = p_tenant RETURNING * INTO cfg;
    IF has_work THEN
        INSERT INTO core.outbox (message_id, tenant_id, kind, dedup_key, payload)
        VALUES (gen_random_uuid(), p_tenant, 'lab.drain', cfg.revision::text,
                jsonb_build_object('revision',cfg.revision));
    END IF;
    INSERT INTO core.audit (tenant_id, principal, operation, resource_id, request_id, change)
    VALUES (p_tenant, p_principal, 'set_lab_enabled', p_tenant, p_request_id,
            jsonb_build_object('enabled',cfg.enabled,'revision',cfg.revision,'cleanup',cfg.cleanup));
    RETURN cfg;
END;
$$;

-- The cleanup worker records confirmed instance termination before calling this.
-- A stale drain message must never modify a later generation.
CREATE FUNCTION core.finish_lab_drain(
    p_tenant uuid, p_revision integer, p_principal text, p_request_id uuid
) RETURNS boolean
LANGUAGE plpgsql AS $$
DECLARE
    cfg core.lab_setting;
BEGIN
    SELECT * INTO cfg FROM core.lab_setting WHERE tenant_id = p_tenant FOR UPDATE;
    IF NOT FOUND OR cfg.enabled OR cfg.revision <> p_revision THEN
        RETURN false;
    END IF;
    IF cfg.cleanup = 'idle' THEN
        RETURN true;
    END IF;
    IF EXISTS (SELECT 1 FROM lab.run WHERE tenant_id = p_tenant
               AND status IN ('queued','running','stopping')) THEN
        RETURN false;
    END IF;
    UPDATE core.lab_setting SET cleanup = 'idle' WHERE tenant_id = p_tenant;
    INSERT INTO core.audit (tenant_id, principal, operation, resource_id, request_id, change)
    VALUES (p_tenant, p_principal, 'finish_lab_drain', p_tenant, p_request_id,
            jsonb_build_object('revision',p_revision,'cleanup','idle'));
    RETURN true;
END;
$$;

-- Roles and mTLS/JWT registration are provisioned per installation.
REVOKE ALL ON SCHEMA core, lab FROM PUBLIC;
REVOKE EXECUTE ON FUNCTION core.require_lab(uuid),
    core.set_lab_enabled(uuid,boolean,integer,text,uuid),
    core.finish_lab_drain(uuid,integer,text,uuid) FROM PUBLIC;
COMMIT;
