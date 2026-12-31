-- Quality checks: a wrong answer becomes a question that every later version of the agent has to answer rightly.
-- Only adds, so version 0.12 still runs on it. It changes agents without asking the checks, as before.

CREATE TABLE checks (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  question text NOT NULL,
  right_answer text NOT NULL DEFAULT '',    -- what a right answer says; a second AI compares
  must_say text[] NOT NULL DEFAULT '{}',    -- these are looked up without an AI
  must_not_say text[] NOT NULL DEFAULT '{}',
  must_use text,                            -- a tool
  must_not_use text,
  wrong_answer text NOT NULL DEFAULT '',    -- what it said, when the person wants to show that
  state text NOT NULL DEFAULT 'proposed' CHECK (state IN ('proposed', 'on', 'off')),
  made_by uuid,
  told_at timestamptz,                      -- when those who look after the agent were told of a proposal
  fixed_at timestamptz,                     -- when a version in use first passed it, and the person who reported it was told
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, tenant_id),
  FOREIGN KEY (made_by, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (made_by),
  CHECK (right_answer <> '' OR cardinality(must_say) + cardinality(must_not_say) > 0 OR must_use IS NOT NULL OR must_not_use IS NOT NULL)
);
CREATE INDEX checks_agent_idx ON checks (agent_id, state);
CREATE INDEX checks_news_idx ON checks (created_at) WHERE state = 'proposed' AND told_at IS NULL;

-- A changed agent that waits for its checks. At most one for each agent.
CREATE TABLE agent_drafts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  instructions text NOT NULL,
  model_overrides jsonb NOT NULL DEFAULT '{}',
  state text NOT NULL DEFAULT 'checking' CHECK (state IN ('checking', 'held', 'used', 'dropped')),
  note text NOT NULL DEFAULT '',            -- why somebody used it although it did not pass
  made_by uuid,
  version int,                              -- the number it got when it went into use
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, tenant_id),
  FOREIGN KEY (made_by, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (made_by)
);
CREATE UNIQUE INDEX agent_drafts_open_idx ON agent_drafts (agent_id) WHERE state IN ('checking', 'held');

CREATE TABLE check_runs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  draft_id uuid REFERENCES agent_drafts(id) ON DELETE CASCADE,   -- none: the version in use is checked
  agent_version int NOT NULL,
  why text NOT NULL CHECK (why IN ('change', 'by hand', 'new check', 'skill', 'limits', 'update', 'day')),
  most_tries int NOT NULL DEFAULT 3 CHECK (most_tries BETWEEN 1 AND 5),
  state text NOT NULL DEFAULT 'running' CHECK (state IN ('running', 'passed', 'failed', 'stopped')),
  started_by uuid NOT NULL,                 -- the work is done for this person, with their rights and on their share of the AI
  created_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (id, tenant_id),
  FOREIGN KEY (started_by, tenant_id) REFERENCES members (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX check_runs_agent_idx ON check_runs (agent_id, created_at DESC);
CREATE INDEX check_runs_running_idx ON check_runs (created_at) WHERE state = 'running';

CREATE TABLE check_results (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  run_id uuid NOT NULL,
  check_id uuid NOT NULL REFERENCES checks(id) ON DELETE CASCADE,
  state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'answering', 'judging', 'passed', 'failed', 'stopped')),
  tries jsonb NOT NULL DEFAULT '[]',        -- every answer with what was said about it, in order
  session_id uuid REFERENCES sessions(id) ON DELETE SET NULL,   -- the one that answers now
  answer text NOT NULL DEFAULT '',          -- waits to be judged
  tools jsonb NOT NULL DEFAULT '[]',
  reason text NOT NULL DEFAULT '',
  judged_by uuid REFERENCES members(id) ON DELETE SET NULL,     -- a person who said that it is right after all
  taken_at timestamptz,                     -- somebody is judging it
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (run_id, check_id),
  FOREIGN KEY (run_id, tenant_id) REFERENCES check_runs (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX check_results_check_idx ON check_results (check_id);
CREATE INDEX check_results_judge_idx ON check_results (updated_at) WHERE state = 'judging';
CREATE UNIQUE INDEX check_results_session_idx ON check_results (session_id) WHERE session_id IS NOT NULL;

-- Something else changed that the answers depend on. The checks run a little later, so that five changes in a row are one run.
CREATE TABLE checks_due (
  agent_id uuid PRIMARY KEY REFERENCES agents(id) ON DELETE CASCADE,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  why text NOT NULL,
  at timestamptz NOT NULL DEFAULT now() + interval '30 seconds'
);
-- When a workspace wants all checks to run again by themselves. They cost AI, so nothing runs unless somebody chose it.
CREATE TABLE check_settings (
  tenant_id uuid PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
  again text NOT NULL DEFAULT 'never' CHECK (again IN ('never', 'update', 'day')),
  program text NOT NULL DEFAULT '',         -- the version of Agent Desk that they ran with last
  ran_on date
);

-- What today cost is added up before every step of every agent, and there are more rows with each answer. With the amount inside the
-- index Postgres does not have to visit the table. The first of them takes the place of usage_day_idx.
CREATE INDEX usage_day_cost_idx ON usage_events (tenant_id, created_at) INCLUDE (cost_usd);
CREATE INDEX usage_agent_cost_idx ON usage_events (agent_id, created_at) INCLUDE (cost_usd);
DROP INDEX usage_day_idx;

-- Whoever looks after an agent sees and changes its checks: its owner, the managers it was given, and admins.
CREATE FUNCTION manages_agent(a uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM agents x JOIN members m ON m.id = me() AND m.tenant_id = x.tenant_id AND m.status = 'active'
    WHERE x.id = a AND x.tenant_id = current_member_tenant() AND (x.owner_member_id = m.id OR m.role IN ('admin', 'owner')
      OR EXISTS (SELECT 1 FROM agent_access g WHERE g.agent_id = x.id AND g.member_id = m.id AND g.role = 'manager'))) $$;

DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['checks', 'agent_drafts', 'check_runs', 'check_results', 'checks_due', 'check_settings'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', r);
    EXECUTE format('CREATE POLICY api_own_workspace ON %I TO app_api USING (tenant_id = (SELECT current_member_tenant())) '
                   'WITH CHECK (tenant_id = (SELECT current_member_tenant()))', r);
    EXECUTE format('CREATE POLICY service_workspace ON %I TO app_worker, app_guard USING (service_sees(tenant_id)) '
                   'WITH CHECK (service_sees(tenant_id))', r);
  END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE, DELETE ON checks TO app_api;
GRANT SELECT, INSERT, UPDATE (state, note, version, updated_at) ON agent_drafts TO app_api;
GRANT SELECT, INSERT, UPDATE (state, finished_at) ON check_runs TO app_api;
GRANT SELECT, INSERT, UPDATE (state, reason, judged_by, updated_at) ON check_results TO app_api;
GRANT SELECT, INSERT, UPDATE (again) ON check_settings TO app_api;
GRANT SELECT, UPDATE (fixed_at, told_at) ON checks TO app_worker;
GRANT SELECT, UPDATE (state, updated_at) ON agent_drafts TO app_worker;
GRANT SELECT, INSERT, UPDATE (state, finished_at) ON check_runs TO app_worker;
GRANT SELECT, INSERT, UPDATE ON check_results TO app_worker;
GRANT SELECT, DELETE ON checks_due TO app_worker;
GRANT SELECT, UPDATE (program, ran_on) ON check_settings TO app_worker;
GRANT SELECT ON agent_drafts TO app_guard;

CREATE POLICY read_mine ON checks AS RESTRICTIVE FOR SELECT TO app_api USING (made_by = (SELECT me()) OR manages_agent(agent_id));
CREATE POLICY report ON checks AS RESTRICTIVE FOR INSERT TO app_api
  WITH CHECK (made_by = (SELECT me()) AND (state = 'proposed' OR manages_agent(agent_id)));
CREATE POLICY change ON checks AS RESTRICTIVE FOR UPDATE TO app_api USING (manages_agent(agent_id));
CREATE POLICY remove ON checks AS RESTRICTIVE FOR DELETE TO app_api USING (manages_agent(agent_id));
CREATE POLICY keepers ON agent_drafts AS RESTRICTIVE TO app_api USING (manages_agent(agent_id));
CREATE POLICY keepers ON check_runs AS RESTRICTIVE TO app_api USING (manages_agent(agent_id));
CREATE POLICY in_my_name ON check_runs AS RESTRICTIVE FOR INSERT TO app_api WITH CHECK (started_by = (SELECT me()));
CREATE POLICY keepers ON check_results AS RESTRICTIVE TO app_api
  USING (EXISTS (SELECT 1 FROM check_runs r WHERE r.id = run_id)) WITH CHECK (EXISTS (SELECT 1 FROM check_runs r WHERE r.id = run_id));

-- The worker puts a changed agent into use, and only like this: when a run for exactly this change is over, every check that is on
-- was in it, and each passed.
CREATE FUNCTION use_draft(d uuid) RETURNS int LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE w agent_drafts; a agents;
BEGIN
  SELECT * INTO w FROM agent_drafts WHERE id = d AND state = 'checking' AND service_sees(tenant_id) FOR UPDATE;
  IF NOT FOUND THEN RETURN NULL; END IF;
  IF NOT EXISTS (SELECT 1 FROM check_runs r WHERE r.draft_id = d AND r.state = 'passed') OR EXISTS (
       SELECT 1 FROM checks c WHERE c.agent_id = w.agent_id AND c.state = 'on' AND NOT EXISTS (
         SELECT 1 FROM check_results x JOIN check_runs r ON r.id = x.run_id WHERE x.check_id = c.id AND r.draft_id = d AND x.state = 'passed')) THEN
    RAISE EXCEPTION 'this version has not passed its checks';
  END IF;
  UPDATE agents SET instructions = w.instructions, model_overrides = w.model_overrides, version = version + 1, updated_at = now()
    WHERE id = w.agent_id RETURNING * INTO a;
  INSERT INTO agent_versions (tenant_id, agent_id, version, instructions, config, created_by) VALUES (a.tenant_id, a.id, a.version, a.instructions,
    jsonb_build_object('name', a.name, 'visibility', a.visibility, 'auto_review', a.auto_review, 'max_concurrency', a.max_concurrency,
                       'model_overrides', a.model_overrides, 'about', a.about), w.made_by);
  UPDATE agent_drafts SET state = 'used', version = a.version, updated_at = now() WHERE id = d;
  RETURN a.version;
END $$;

-- A check only looks at what an agent would do. Whatever a program gets wrong, there is nothing a person could be asked to allow,
-- and so no payment, refund, discount, leave or answer to a customer that could come out of it.
CREATE FUNCTION never_from_a_check() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM sessions s WHERE s.id = NEW.session_id AND s.options ? 'check') THEN
    RAISE EXCEPTION 'a quality check asks for nothing and does nothing';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER never_from_a_check BEFORE INSERT ON approvals FOR EACH ROW EXECUTE FUNCTION never_from_a_check();

CREATE FUNCTION checks_after_skill() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF TG_OP = 'UPDATE' AND NEW.body = OLD.body AND NEW.description = OLD.description THEN RETURN NULL; END IF;
  INSERT INTO checks_due (agent_id, tenant_id, why)
    SELECT DISTINCT r.agent_id, r.tenant_id, 'skill' FROM check_runs r JOIN check_results x ON x.run_id = r.id
      JOIN checks c ON c.id = x.check_id AND c.state = 'on'
      WHERE r.tenant_id = OLD.tenant_id AND x.tries @> jsonb_build_array(jsonb_build_object('tools', jsonb_build_array(jsonb_build_object('skill', OLD.name))))
    ON CONFLICT (agent_id) DO UPDATE SET at = EXCLUDED.at, why = EXCLUDED.why;
  RETURN NULL;
END $$;
CREATE TRIGGER checks_after_skill AFTER UPDATE OR DELETE ON skills FOR EACH ROW EXECUTE FUNCTION checks_after_skill();
CREATE FUNCTION checks_after_limits() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE a uuid := CASE WHEN TG_OP = 'DELETE' THEN OLD.agent_id ELSE NEW.agent_id END;
BEGIN
  INSERT INTO checks_due (agent_id, tenant_id, why) SELECT x.id, x.tenant_id, 'limits' FROM agents x
    WHERE x.id = a AND EXISTS (SELECT 1 FROM checks c WHERE c.agent_id = a AND c.state = 'on')
    ON CONFLICT (agent_id) DO UPDATE SET at = EXCLUDED.at, why = EXCLUDED.why;
  RETURN NULL;
END $$;
CREATE TRIGGER checks_after_limits AFTER INSERT OR UPDATE OR DELETE ON agent_limits FOR EACH ROW EXECUTE FUNCTION checks_after_limits();

REVOKE ALL ON FUNCTION manages_agent(uuid), use_draft(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION manages_agent(uuid) TO app_api;
GRANT EXECUTE ON FUNCTION use_draft(uuid) TO app_worker;
