-- Who may touch what. Three services, three database roles; Postgres enforces the split, not the code.
--
--   app_api     serves people's requests. Sees only the workspace of the member it is acting for.
--   app_worker  runs the agents. Cannot read secrets, approve anything or write payments.
--   app_guard   holds secrets, records decisions and approvals, and moves money.
--
-- The roles themselves are created by `python -m app.cli bootstrap-db`. Migrations run as app_owner,
-- which owns the tables and is therefore not limited by the policies below; no service uses it.

GRANT USAGE ON SCHEMA public TO app_api, app_worker, app_guard;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_api, app_worker, app_guard;

-- ------------------------------------------------------------ api
GRANT SELECT ON tenants, members, approvers, agents, agent_versions, agent_access, threads, messages, sessions, events,
  schedules, approvals, connector_installs, agent_connectors, slack_links, payouts, payment_requests, skills,
  skill_versions, memories, notifications, alerts, usage_events, audit_log, outbox TO app_api;
GRANT SELECT (id, tenant_id, member_id, name, prefix, created_at, last_used_at, revoked_at) ON api_keys TO app_api;
GRANT INSERT ON api_keys, agents, agent_versions, agent_access, threads, messages, sessions, events, schedules, skills,
  skill_versions, audit_log, outbox, link_codes TO app_api;
GRANT SELECT, INSERT, UPDATE ON idempotency_keys TO app_api;
GRANT UPDATE (name, daily_cost_limit_usd) ON tenants TO app_api;
GRANT UPDATE (display_name, timezone) ON members TO app_api;
GRANT UPDATE (revoked_at) ON api_keys TO app_api;
GRANT UPDATE (name, instructions, model_overrides, auto_review, visibility, max_concurrency, version, updated_at) ON agents TO app_api;
GRANT UPDATE ON schedules, skills TO app_api;
GRANT UPDATE (role) ON agent_access TO app_api;
GRANT UPDATE (title, updated_at) ON threads TO app_api;
GRANT UPDATE (last_seq, status, updated_at, finished_at) ON sessions TO app_api;
GRANT UPDATE (read_at) ON notifications TO app_api;
GRANT UPDATE (acknowledged_at) ON alerts TO app_api;
GRANT DELETE ON agent_access, schedules, skills, memories TO app_api;

-- ------------------------------------------------------------ worker
GRANT SELECT ON tenants, members, agents, agent_access, threads, messages, sessions, events, schedules, slack_links, member_identities,
  link_codes, skills, skill_versions, memories, notifications, usage_events, outbox, webhook_events TO app_worker;
GRANT INSERT ON threads, messages, sessions, events, member_identities, skills, skill_versions, memories, notifications,
  usage_events, audit_log, outbox, webhook_events TO app_worker;
GRANT UPDATE (title, updated_at) ON threads TO app_worker;
GRANT UPDATE (status, last_seq, lease_token, lease_until, dirty, updated_at, finished_at, title) ON sessions TO app_worker;
GRANT UPDATE (next_run_at, last_run_at, enabled) ON schedules TO app_worker;
GRANT UPDATE (member_id) ON member_identities TO app_worker;
GRANT UPDATE (description, body, version, updated_at) ON skills TO app_worker;
GRANT UPDATE (attempts, next_try_at, last_error, published_at) ON outbox TO app_worker;
GRANT DELETE ON link_codes, outbox, webhook_events, idempotency_keys TO app_worker;
GRANT SELECT (created_at) ON idempotency_keys TO app_worker;

-- ------------------------------------------------------------ guard
GRANT SELECT ON ALL TABLES IN SCHEMA public TO app_guard;
GRANT INSERT, UPDATE, DELETE ON invites, approvers, policy_rules, grants, connector_installs, agent_connectors,
  vault_secrets, oauth_states, slack_links, payment_accounts, payees, payment_limits TO app_guard;
GRANT INSERT, UPDATE ON approvals, decisions, payouts, payment_requests, alerts TO app_guard;
GRANT INSERT ON members, events, notifications, usage_events, audit_log, outbox, webhook_events TO app_guard;
GRANT UPDATE (role, status, subject, display_name, email) ON members TO app_guard;
GRANT UPDATE (trusted_hosts, status) ON tenants TO app_guard;
GRANT UPDATE (last_seq, tainted, updated_at) ON sessions TO app_guard;
GRANT UPDATE (status, paused_reason, updated_at) ON agents TO app_guard;

-- ------------------------------------------------------------ row-level security
-- The api must name a member, and that member must really belong to the workspace. A query that
-- forgets its WHERE clause still cannot return another workspace's rows.
CREATE FUNCTION current_member_tenant() RETURNS uuid
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT m.tenant_id FROM members m
  WHERE m.id = nullif(current_setting('app.member_id', true), '')::uuid
    AND m.tenant_id = nullif(current_setting('app.tenant_id', true), '')::uuid
    AND m.status = 'active'
$$;

-- The worker and the guard act for one workspace at a time, or say plainly that they are doing
-- system work (the queue relay, expiry, settlement). The api role has no such switch.
CREATE FUNCTION service_sees(t uuid) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT coalesce(current_setting('app.system', true), '') = 'on'
      OR t::text = coalesce(current_setting('app.tenant_id', true), '')
$$;

DO $$
DECLARE r record; col text;
BEGIN
  FOR r IN SELECT c.relname FROM pg_class c WHERE c.relnamespace = 'public'::regnamespace AND c.relkind = 'r'
           AND c.relname NOT IN ('alembic_version', 'webhook_events')
  LOOP
    col := CASE WHEN r.relname = 'tenants' THEN 'id' ELSE 'tenant_id' END;
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', r.relname);
    EXECUTE format('CREATE POLICY api_own_workspace ON %I TO app_api '
                   'USING (%I = (SELECT current_member_tenant())) WITH CHECK (%I = (SELECT current_member_tenant()))',
                   r.relname, col, col);
    EXECUTE format('CREATE POLICY service_workspace ON %I TO app_worker, app_guard '
                   'USING (service_sees(%I)) WITH CHECK (service_sees(%I))', r.relname, col, col);
  END LOOP;
END $$;

-- Before a request has a workspace, the api may ask exactly three questions.
CREATE FUNCTION lookup_memberships(p_subject text)
RETURNS TABLE (tenant_id uuid, tenant_name text, member_id uuid, role text)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT m.tenant_id, t.name, m.id, m.role FROM members m JOIN tenants t ON t.id = m.tenant_id
  WHERE m.subject = p_subject AND m.status = 'active' ORDER BY m.created_at
$$;

CREATE FUNCTION lookup_api_key(p_prefix text)
RETURNS TABLE (tenant_id uuid, member_id uuid, role text, key_hash text)
LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  UPDATE api_keys k SET last_used_at = now() FROM members m
  WHERE k.prefix = p_prefix AND k.revoked_at IS NULL AND m.id = k.member_id AND m.status = 'active'
  RETURNING k.tenant_id, k.member_id, m.role, k.key_hash
$$;

-- Records a verified Slack delivery and queues it, once per Slack event id.
CREATE FUNCTION receive_slack_event(p_event_id text, p_team_id text, p_payload jsonb) RETURNS boolean
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE v_tenant uuid; n int;
BEGIN
  SELECT tenant_id INTO v_tenant FROM slack_links WHERE team_id = p_team_id;
  IF v_tenant IS NULL THEN RETURN false; END IF;
  INSERT INTO webhook_events (source, event_id) VALUES ('slack', p_event_id) ON CONFLICT DO NOTHING;
  GET DIAGNOSTICS n = ROW_COUNT;
  IF n = 1 THEN
    INSERT INTO outbox (tenant_id, topic, payload) VALUES (v_tenant, 'slack.message', p_payload);
  END IF;
  RETURN true;
END $$;

REVOKE ALL ON FUNCTION current_member_tenant(), lookup_memberships(text), lookup_api_key(text),
  receive_slack_event(text, text, jsonb) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION current_member_tenant(), lookup_memberships(text), lookup_api_key(text),
  receive_slack_event(text, text, jsonb) TO app_api;

-- The history tables stay as written, whoever asks.
CREATE FUNCTION refuse_change() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION '% is append-only', TG_TABLE_NAME;
END $$;
CREATE TRIGGER events_append_only BEFORE UPDATE ON events FOR EACH ROW EXECUTE FUNCTION refuse_change();
CREATE TRIGGER audit_append_only BEFORE UPDATE ON audit_log FOR EACH ROW EXECUTE FUNCTION refuse_change();
