-- A company with many people: teams, one private memory for each person, a fair turn, and walls between colleagues.
-- Only adds, so version 0.9 still runs on it.

-- ------------------------------------------------------------ teams, and who answers when
ALTER TABLE members ADD CONSTRAINT members_id_tenant_key UNIQUE (id, tenant_id);
CREATE TABLE teams (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL,
  manager_id uuid,
  stand_in_id uuid,   -- answers while the manager is away
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, tenant_id),
  -- both columns together, so that nobody from another workspace can become a manager here
  FOREIGN KEY (manager_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (manager_id),
  FOREIGN KEY (stand_in_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (stand_in_id)
);
CREATE UNIQUE INDEX teams_name_idx ON teams (tenant_id, lower(name));
ALTER TABLE members
  ADD COLUMN team_id uuid,
  ADD COLUMN away_until timestamptz,
  ADD COLUMN memory_on boolean NOT NULL DEFAULT true,
  ADD COLUMN ai_usd_a_day numeric(8,2) CHECK (ai_usd_a_day > 0),   -- NULL: what everybody gets
  ADD FOREIGN KEY (team_id, tenant_id) REFERENCES teams (id, tenant_id) ON DELETE SET NULL (team_id);
ALTER TABLE tenants ADD COLUMN person_ai_usd_a_day numeric(8,2) CHECK (person_ai_usd_a_day > 0);
ALTER TABLE teams ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_own_workspace ON teams TO app_api USING (tenant_id = (SELECT current_member_tenant()));
CREATE POLICY service_workspace ON teams TO app_worker, app_guard USING (service_sees(tenant_id)) WITH CHECK (service_sees(tenant_id));
-- Teams decide whose yes counts, so only the guard writes them, like approvers.
GRANT SELECT ON teams TO app_api, app_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON teams TO app_guard;
GRANT UPDATE (team_id, away_until, ai_usd_a_day) ON members TO app_guard;
GRANT UPDATE (memory_on) ON members TO app_api;
GRANT UPDATE (person_ai_usd_a_day) ON tenants TO app_guard;

-- Who answers a request of this person that is their manager's to decide. Looked up when it is shown and again when it is
-- answered, so a request moves by itself when the manager leaves for a holiday. Nobody decides about themselves, except an
-- owner who is alone.
CREATE FUNCTION deciders(person uuid) RETURNS TABLE (member_id uuid)
LANGUAGE sql STABLE AS $$
  WITH me AS (SELECT * FROM members WHERE id = person),
  others AS (SELECT m.id, m.role, coalesce(m.away_until, '-infinity') < now() AS here FROM members m JOIN me ON me.tenant_id = m.tenant_id
             WHERE m.status = 'active' AND m.subject IS NOT NULL AND m.id <> me.id),
  ladder AS (
    SELECT o.id, 1 AS step FROM me JOIN teams t ON t.id = me.team_id JOIN others o ON o.id = t.manager_id AND o.here
    UNION ALL SELECT o.id, 2 FROM me JOIN teams t ON t.id = me.team_id JOIN others o ON o.id = t.stand_in_id AND o.here
    UNION ALL SELECT o.id, 3 FROM others o WHERE o.here AND o.role IN ('admin', 'owner')
    UNION ALL SELECT o.id, 4 FROM others o WHERE o.role IN ('admin', 'owner')
    UNION ALL SELECT me.id, 5 FROM me WHERE me.role = 'owner')
  SELECT DISTINCT id FROM ladder WHERE step = (SELECT min(step) FROM ladder)
$$;

ALTER TABLE approvals ADD COLUMN for_manager boolean NOT NULL DEFAULT false;
-- A rule can say that the manager answers, not the person. Such a rule is always locked, or people could loosen it.
ALTER TABLE policy_rules ADD COLUMN by_manager boolean NOT NULL DEFAULT false,
  ADD CHECK (NOT by_manager OR (scope = 'admin' AND locked AND effect = 'ask'));

-- ------------------------------------------------------------ one memory for each person, whichever agent they talk to
ALTER TABLE memories ALTER COLUMN agent_id DROP NOT NULL,   -- NULL: the person wrote it
  DROP CONSTRAINT memories_agent_id_fkey,
  ADD FOREIGN KEY (agent_id) REFERENCES agents(id) ON DELETE SET NULL,
  ADD COLUMN updated_at timestamptz NOT NULL DEFAULT now(),
  ADD COLUMN embedded_by text;   -- which model made the vector; vectors of two models cannot be compared
CREATE INDEX memories_member_idx ON memories (member_id, created_at DESC);
GRANT INSERT, UPDATE (content, embedding, embedded_by, updated_at) ON memories TO app_api;
GRANT UPDATE (content, embedding, embedded_by, updated_at, agent_id) ON memories TO app_worker;

-- What an agent wants to remember after reading outside text. Every agent would believe it later, so the person says yes first.
CREATE TABLE memory_proposals (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  content text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memory_proposals_idx ON memory_proposals (member_id, created_at);
ALTER TABLE memory_proposals ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_own_workspace ON memory_proposals TO app_api USING (tenant_id = (SELECT current_member_tenant()));
CREATE POLICY service_workspace ON memory_proposals TO app_worker, app_guard USING (service_sees(tenant_id)) WITH CHECK (service_sees(tenant_id));
GRANT SELECT, DELETE ON memory_proposals TO app_api;
GRANT SELECT, INSERT ON memory_proposals TO app_worker;
GRANT SELECT ON memory_proposals TO app_guard;

-- ------------------------------------------------------------ a fair turn
-- Work that has to wait because its person, or its agent, is busy enough. It keeps its place here, not in the queue.
ALTER TABLE sessions ADD COLUMN queued_at timestamptz;
GRANT UPDATE (queued_at) ON sessions TO app_worker;
CREATE INDEX sessions_queued_idx ON sessions (tenant_id, queued_at) WHERE queued_at IS NOT NULL;
CREATE INDEX sessions_busy_person_idx ON sessions (requested_by) WHERE lease_token IS NOT NULL;
CREATE INDEX sessions_waiting_idx ON sessions (tenant_id, woken_at) WHERE status = 'running' AND lease_token IS NULL;
-- Three at once was right for one person. Nobody chose it: it was the number that a new agent got.
ALTER TABLE agents ALTER COLUMN max_concurrency SET DEFAULT 10;
UPDATE agents SET max_concurrency = 10 WHERE max_concurrency = 3;

-- How many pieces of work in this workspace were there before this one and wait too. A number, nothing about whose they are.
CREATE FUNCTION waiting_before(one uuid) RETURNS int
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT count(o.id)::int FROM sessions s JOIN sessions o ON o.tenant_id = s.tenant_id AND o.id <> s.id AND o.status = 'running'
    AND o.lease_token IS NULL AND coalesce(o.queued_at, o.woken_at) < coalesce(s.queued_at, s.woken_at)
  WHERE s.id = one AND s.status = 'running' AND s.lease_token IS NULL
$$;
REVOKE ALL ON FUNCTION waiting_before(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION waiting_before(uuid) TO app_api;

-- Whose AI money it was. Filled in here, so that it is right whichever program writes the row.
ALTER TABLE usage_events ADD COLUMN member_id uuid;
UPDATE usage_events u SET member_id = s.requested_by FROM sessions s WHERE s.id = u.session_id;
CREATE INDEX usage_member_idx ON usage_events (member_id, created_at);
CREATE FUNCTION usage_whose() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  NEW.member_id := (SELECT s.requested_by FROM sessions s WHERE s.id = NEW.session_id);
  RETURN NEW;
END $$;
CREATE TRIGGER usage_whose BEFORE INSERT ON usage_events FOR EACH ROW EXECUTE FUNCTION usage_whose();

-- ------------------------------------------------------------ walls between colleagues
-- Until here the database kept workspaces apart, and the program kept the people in one apart. Now the database does both: a
-- query of the api that forgets whose chats it may read finds nothing. It holds for admins and owners too.
CREATE FUNCTION me() RETURNS uuid LANGUAGE sql STABLE AS $$ SELECT nullif(current_setting('app.member_id', true), '')::uuid $$;
CREATE POLICY only_mine ON sessions AS RESTRICTIVE TO app_api USING (requested_by = (SELECT me()));
CREATE POLICY only_mine ON events AS RESTRICTIVE TO app_api USING (EXISTS (SELECT 1 FROM sessions s WHERE s.id = session_id));
-- A shared conversation is a Slack channel: people who took part have a session of their own in it.
CREATE POLICY only_mine ON threads AS RESTRICTIVE TO app_api USING (created_by = (SELECT me())
  OR (surface = 'shared' AND EXISTS (SELECT 1 FROM sessions s WHERE s.thread_id = threads.id)));
CREATE POLICY only_mine ON messages AS RESTRICTIVE TO app_api USING (EXISTS (SELECT 1 FROM threads t WHERE t.id = thread_id));
CREATE POLICY only_mine ON approvals AS RESTRICTIVE TO app_api USING (requested_by = (SELECT me()));
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['memories', 'memory_proposals', 'list_rows', 'notifications', 'schedules', 'idempotency_keys'] LOOP
    EXECUTE format('CREATE POLICY only_mine ON %I AS RESTRICTIVE TO app_api USING (member_id = (SELECT me()))', r);
  END LOOP;
END $$;
