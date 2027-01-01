-- Rooms, where several people and agents talk in one conversation, and jobs, whose steps run for days.
-- Only adds, so version 0.11 still runs on it. It shows no rooms and leaves the steps of a job where they are.

-- ------------------------------------------------------------ rooms
-- A room is a thread without an agent of its own. Whether one may read it depends on nothing but being in it.
ALTER TABLE threads ALTER COLUMN agent_id DROP NOT NULL;
ALTER TABLE threads ADD COLUMN room boolean NOT NULL DEFAULT false;
ALTER TABLE threads ADD CONSTRAINT threads_room_or_agent CHECK (CASE WHEN room THEN agent_id IS NULL AND surface = 'shared' ELSE agent_id IS NOT NULL END);
CREATE TABLE rooms (
  id uuid PRIMARY KEY REFERENCES threads(id) ON DELETE CASCADE,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL,
  about text NOT NULL DEFAULT '',
  open boolean NOT NULL DEFAULT false,      -- anyone in the company finds it and may walk in
  keeper_id uuid,                           -- who may close it and take people out
  closed_at timestamptz,                    -- still to be read, and nothing new is written
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, tenant_id),
  FOREIGN KEY (keeper_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (keeper_id)
);
CREATE INDEX rooms_tenant_idx ON rooms (tenant_id);
CREATE TABLE room_people (
  room_id uuid NOT NULL,
  tenant_id uuid NOT NULL,
  member_id uuid NOT NULL,
  added_by uuid REFERENCES members(id) ON DELETE SET NULL,
  joined_at timestamptz NOT NULL DEFAULT now(),
  read_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (room_id, member_id),
  FOREIGN KEY (room_id, tenant_id) REFERENCES rooms (id, tenant_id) ON DELETE CASCADE,
  FOREIGN KEY (member_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX room_people_member_idx ON room_people (member_id);
CREATE TABLE room_agents (
  room_id uuid NOT NULL,
  tenant_id uuid NOT NULL,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  PRIMARY KEY (room_id, agent_id),
  FOREIGN KEY (room_id, tenant_id) REFERENCES rooms (id, tenant_id) ON DELETE CASCADE
);
ALTER TABLE messages ADD COLUMN asked_by uuid REFERENCES members(id) ON DELETE SET NULL;  -- in a room: whom an agent answers
CREATE INDEX sessions_room_idx ON sessions (thread_id, agent_id, requested_by) WHERE surface = 'shared';

-- Asked by the policies below. They look past the policies themselves, or each would ask the other without end.
CREATE FUNCTION in_room(r uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM room_people p WHERE p.room_id = r AND p.member_id = me()) $$;
CREATE FUNCTION room_is_open(r uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM rooms x WHERE x.id = r AND x.open AND x.closed_at IS NULL AND x.tenant_id = current_member_tenant()) $$;
CREATE FUNCTION keeps_room(r uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM rooms x WHERE x.id = r AND x.keeper_id = me()) $$;
-- People in a room bring others in. From outside one can only walk into an open one, or into a new one of one's own.
CREATE FUNCTION may_bring(r uuid, person uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT in_room(r) OR (person = me() AND (room_is_open(r) OR
    (keeps_room(r) AND NOT EXISTS (SELECT 1 FROM room_people p WHERE p.room_id = r)))) $$;

-- ------------------------------------------------------------ jobs
CREATE TABLE jobs (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  title text NOT NULL,
  goal text NOT NULL DEFAULT '',
  owner_id uuid NOT NULL,                   -- agents do their steps for this person, with this person's yes
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,        -- the agent that planned it, if one did
  approval_id uuid UNIQUE REFERENCES approvals(id) ON DELETE SET NULL,  -- and the yes to its plan: one yes, one job
  room_id uuid REFERENCES rooms(id) ON DELETE SET NULL,
  state text NOT NULL DEFAULT 'running' CHECK (state IN ('running', 'paused', 'done', 'cancelled')),
  note text,                                -- why it is paused
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz,
  UNIQUE (id, tenant_id),
  FOREIGN KEY (owner_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX jobs_running_idx ON jobs (updated_at) WHERE state = 'running';
CREATE INDEX jobs_owner_idx ON jobs (owner_id, updated_at DESC);
CREATE INDEX jobs_room_idx ON jobs (room_id) WHERE room_id IS NOT NULL;
CREATE TABLE job_steps (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  job_id uuid NOT NULL,
  number int NOT NULL CHECK (number BETWEEN 1 AND 99),
  title text NOT NULL,
  details text NOT NULL DEFAULT '',
  member_id uuid,                           -- a person does it, or an agent; neither when they are gone
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  after int[] NOT NULL DEFAULT '{}',        -- the steps that have to be over first
  not_before timestamptz,
  due date,
  state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'doing', 'done', 'failed', 'skipped')),
  result text NOT NULL DEFAULT '',          -- what the later steps are told
  problem text,
  session_id uuid REFERENCES sessions(id) ON DELETE SET NULL,
  started_at timestamptz,
  finished_at timestamptz,
  finished_by uuid REFERENCES members(id) ON DELETE SET NULL,
  reminded_at timestamptz,
  UNIQUE (job_id, number),
  CHECK (member_id IS NULL OR agent_id IS NULL),
  CHECK (NOT number = ANY (after)),
  FOREIGN KEY (job_id, tenant_id) REFERENCES jobs (id, tenant_id) ON DELETE CASCADE,
  FOREIGN KEY (member_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (member_id)
);
CREATE INDEX job_steps_person_idx ON job_steps (member_id, state);
CREATE INDEX job_steps_doing_idx ON job_steps (job_id) WHERE state = 'doing';
-- One piece of work belongs to one step, so a step can never be running twice.
CREATE UNIQUE INDEX job_steps_session_idx ON job_steps (session_id) WHERE session_id IS NOT NULL;
-- What happened, in the order it happened. Added to and never changed.
CREATE TABLE job_log (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  tenant_id uuid NOT NULL,
  job_id uuid NOT NULL,
  step int,
  member_id uuid REFERENCES members(id) ON DELETE SET NULL,
  what text NOT NULL,                       -- planned, started, done, failed, skipped, again, changed, added, reminded, paused, resumed, cancelled, finished, moved
  detail text NOT NULL DEFAULT '',
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (job_id, tenant_id) REFERENCES jobs (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX job_log_job_idx ON job_log (job_id, id);

CREATE FUNCTION owns_job(j uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM jobs x WHERE x.id = j AND x.owner_id = me()) $$;
-- Its owner, everybody with a step in it, and the people of its room.
CREATE FUNCTION sees_job(j uuid) RETURNS boolean LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM jobs x WHERE x.id = j AND x.tenant_id = current_member_tenant() AND (x.owner_id = me()
    OR in_room(x.room_id) OR EXISTS (SELECT 1 FROM job_steps s WHERE s.job_id = x.id AND s.member_id = me()))) $$;

-- ------------------------------------------------------------ who may touch what
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['rooms', 'room_people', 'room_agents', 'jobs', 'job_steps', 'job_log'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', r);
    EXECUTE format('CREATE POLICY api_own_workspace ON %I TO app_api USING (tenant_id = (SELECT current_member_tenant())) '
                   'WITH CHECK (tenant_id = (SELECT current_member_tenant()))', r);
    EXECUTE format('CREATE POLICY service_workspace ON %I TO app_worker, app_guard USING (service_sees(tenant_id)) '
                   'WITH CHECK (service_sees(tenant_id))', r);
  END LOOP;
END $$;
GRANT SELECT, INSERT, UPDATE (name, about, open, keeper_id, closed_at) ON rooms TO app_api;
GRANT SELECT, INSERT, DELETE, UPDATE (read_at) ON room_people TO app_api;
GRANT SELECT, INSERT, DELETE ON room_agents TO app_api;
GRANT SELECT, INSERT, UPDATE (state, note, updated_at, finished_at) ON jobs TO app_api;
GRANT SELECT, INSERT, DELETE, UPDATE ON job_steps TO app_api;
GRANT SELECT, INSERT ON job_log TO app_api, app_worker, app_guard;
GRANT SELECT ON rooms, room_people, room_agents TO app_worker, app_guard;
GRANT SELECT, UPDATE (owner_id, state, note, updated_at, finished_at) ON jobs TO app_worker;
GRANT SELECT, UPDATE (state, result, problem, session_id, started_at, finished_at, finished_by, reminded_at) ON job_steps TO app_worker;
GRANT SELECT, INSERT ON jobs, job_steps TO app_guard;
GRANT UPDATE (owner_id, state, note, updated_at) ON jobs TO app_guard;    -- somebody leaves the company
GRANT UPDATE (keeper_id) ON rooms TO app_guard;
GRANT DELETE ON room_people TO app_guard;
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO app_api, app_worker, app_guard;

-- Walls between colleagues, as in 0008 and 0009. They hold for admins and owners of the workspace too.
DROP POLICY only_mine ON threads;
CREATE POLICY only_mine ON threads AS RESTRICTIVE TO app_api
  USING (CASE WHEN room THEN in_room(id)
         ELSE created_by = (SELECT me()) OR (surface = 'shared' AND EXISTS (SELECT 1 FROM sessions s WHERE s.thread_id = threads.id)) END)
  WITH CHECK (created_by = (SELECT me()) OR in_room(id) OR (NOT room AND surface = 'shared' AND EXISTS (SELECT 1 FROM sessions s WHERE s.thread_id = threads.id)));
CREATE POLICY only_mine ON rooms AS RESTRICTIVE TO app_api USING (open OR in_room(id)) WITH CHECK (in_room(id) OR keeper_id = (SELECT me()));
CREATE POLICY read_mine ON room_people AS RESTRICTIVE FOR SELECT TO app_api USING (in_room(room_id) OR room_is_open(room_id));
CREATE POLICY bring_in ON room_people AS RESTRICTIVE FOR INSERT TO app_api WITH CHECK (may_bring(room_id, member_id));
CREATE POLICY mark_read ON room_people AS RESTRICTIVE FOR UPDATE TO app_api USING (member_id = (SELECT me()));
CREATE POLICY take_out ON room_people AS RESTRICTIVE FOR DELETE TO app_api USING (member_id = (SELECT me()) OR keeps_room(room_id));
CREATE POLICY read_mine ON room_agents AS RESTRICTIVE FOR SELECT TO app_api USING (in_room(room_id) OR room_is_open(room_id));
CREATE POLICY bring_in ON room_agents AS RESTRICTIVE FOR INSERT TO app_api WITH CHECK (in_room(room_id));
CREATE POLICY take_out ON room_agents AS RESTRICTIVE FOR DELETE TO app_api USING (in_room(room_id));
CREATE POLICY read_mine ON jobs AS RESTRICTIVE FOR SELECT TO app_api USING (sees_job(id) OR owner_id = (SELECT me()));
CREATE POLICY start_mine ON jobs AS RESTRICTIVE FOR INSERT TO app_api WITH CHECK (owner_id = (SELECT me()) AND (room_id IS NULL OR in_room(room_id)));
CREATE POLICY change_mine ON jobs AS RESTRICTIVE FOR UPDATE TO app_api USING (owner_id = (SELECT me()));
CREATE POLICY read_mine ON job_steps AS RESTRICTIVE FOR SELECT TO app_api USING (sees_job(job_id));
CREATE POLICY plan_mine ON job_steps AS RESTRICTIVE FOR INSERT TO app_api WITH CHECK (owns_job(job_id));
CREATE POLICY change_mine ON job_steps AS RESTRICTIVE FOR UPDATE TO app_api USING (owns_job(job_id) OR member_id = (SELECT me()));
CREATE POLICY drop_mine ON job_steps AS RESTRICTIVE FOR DELETE TO app_api USING (owns_job(job_id));
CREATE POLICY read_mine ON job_log AS RESTRICTIVE FOR SELECT TO app_api USING (sees_job(job_id));
CREATE POLICY write_mine ON job_log AS RESTRICTIVE FOR INSERT TO app_api WITH CHECK (member_id = (SELECT me()) AND sees_job(job_id));

-- A colleague says that their step is done, and can change nothing else about it. A step that is over stays over, except when
-- the owner of the job wants it done again.
CREATE FUNCTION step_from_api() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_user = 'app_api' THEN  -- asked on its own, because the other services may not call what comes next
    IF NOT owns_job(OLD.job_id) AND NOT (OLD.state = 'doing' AND NEW.state = 'done' AND OLD.member_id = me()
        AND to_jsonb(NEW) - '{state,result,finished_at,finished_by}'::text[] = to_jsonb(OLD) - '{state,result,finished_at,finished_by}'::text[]) THEN
      RAISE EXCEPTION 'only the owner of a job changes its plan';
    END IF;
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER step_from_api BEFORE UPDATE ON job_steps FOR EACH ROW EXECUTE FUNCTION step_from_api();
-- A plan that an agent made has a person's yes behind it, whichever program writes the row.
CREATE FUNCTION plan_has_yes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.agent_id IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM approvals a WHERE a.id = NEW.approval_id AND a.tenant_id = NEW.tenant_id AND a.status = 'allowed'
         AND a.tool_name = 'plan_job' AND a.requested_by = NEW.owner_id) THEN
    RAISE EXCEPTION 'a plan that an agent made needs a person''s yes';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER plan_has_yes BEFORE INSERT ON jobs FOR EACH ROW EXECUTE FUNCTION plan_has_yes();

-- Which agents are at work in a room, and for whom. Everybody in the room may know that, and nothing of what they do.
CREATE FUNCTION room_work(r uuid) RETURNS TABLE (session_id uuid, agent text, for_id uuid, for_name text, status text, approvals int,
                                                 last_tool text, helpers jsonb)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT s.id, a.name, s.requested_by, m.display_name, s.status,
    (SELECT count(*)::int FROM approvals v JOIN sessions x ON x.id = v.session_id WHERE x.root_id = s.root_id AND v.status = 'waiting'
      AND NOT call_closed(v.session_id, v.call_id)),
    (SELECT e.payload->>'name' FROM events e WHERE e.session_id = s.id AND e.type = 'tool_call' ORDER BY e.seq DESC LIMIT 1),
    (SELECT coalesce(jsonb_agg(jsonb_build_object('agent', ha.name, 'status', h.status) ORDER BY h.created_at), '[]') FROM sessions h
      JOIN agents ha ON ha.id = h.agent_id WHERE h.root_id = s.root_id AND h.id <> s.id AND h.options ? 'asked_by' AND h.status IN ('running', 'waiting'))
  FROM sessions s JOIN agents a ON a.id = s.agent_id JOIN members m ON m.id = s.requested_by
  WHERE s.thread_id = r AND s.kind <> 'subagent' AND s.status IN ('running', 'waiting') AND in_room(r)
    AND EXISTS (SELECT 1 FROM room_people p WHERE p.room_id = r AND p.member_id = s.requested_by) ORDER BY s.created_at
$$;
REVOKE ALL ON FUNCTION in_room(uuid), room_is_open(uuid), keeps_room(uuid), may_bring(uuid, uuid), owns_job(uuid), sees_job(uuid), room_work(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION in_room(uuid), room_is_open(uuid), keeps_room(uuid), may_bring(uuid, uuid), owns_job(uuid), sees_job(uuid), room_work(uuid) TO app_api;
