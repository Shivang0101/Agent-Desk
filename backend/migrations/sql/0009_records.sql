-- What a company knows and keeps: documents, customers, tickets, tasks and leave. People use them on pages and agents
-- through the guard, so both see the same rows and the same rules hold for both.
-- Only adds, so version 0.10 still runs on it.

-- ------------------------------------------------------------ documents, which agents answer from
CREATE TABLE documents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  title text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('policy', 'prices', 'guide', 'other')),
  file_name text NOT NULL,
  size_bytes int NOT NULL,
  version int NOT NULL DEFAULT 1,
  pages int NOT NULL DEFAULT 0,
  state text NOT NULL DEFAULT 'reading' CHECK (state IN ('reading', 'ready', 'failed')),
  problem text,        -- why it could not be read
  uploaded_by uuid REFERENCES members(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, tenant_id)
);
CREATE UNIQUE INDEX documents_title_idx ON documents (tenant_id, lower(title));
-- The file itself, only until the worker has read it. A new version waits here while the old one still answers.
CREATE TABLE document_files (
  document_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL,
  bytes bytea NOT NULL,
  attempts int NOT NULL DEFAULT 0,
  taken_at timestamptz,   -- a worker reads it since then
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (document_id, tenant_id) REFERENCES documents (id, tenant_id) ON DELETE CASCADE
);
CREATE TABLE document_pieces (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  document_id uuid NOT NULL,
  page int NOT NULL,
  seq int NOT NULL,      -- the order in the document
  heading text NOT NULL DEFAULT '',
  content text NOT NULL,
  search tsvector NOT NULL,
  embedding vector(1536),
  embedded_by text,
  FOREIGN KEY (document_id, tenant_id) REFERENCES documents (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX document_pieces_doc_idx ON document_pieces (document_id, seq);
CREATE INDEX document_pieces_tenant_idx ON document_pieces (tenant_id);
CREATE INDEX document_pieces_search_idx ON document_pieces USING gin (search);
CREATE INDEX document_pieces_new_idx ON document_pieces (tenant_id) WHERE embedding IS NULL;

-- ------------------------------------------------------------ customers and tickets
CREATE TABLE customers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL,
  company text NOT NULL DEFAULT '',
  email text NOT NULL DEFAULT '',
  phone text NOT NULL DEFAULT '',
  stage text NOT NULL DEFAULT 'customer' CHECK (stage IN ('lead', 'customer', 'past')),
  notes text NOT NULL DEFAULT '',
  owner_id uuid,         -- the colleague who looks after them
  created_by uuid,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,   -- the agent that wrote it down, if one did
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (id, tenant_id),
  FOREIGN KEY (owner_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (owner_id),
  FOREIGN KEY (created_by, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (created_by)
);
CREATE UNIQUE INDEX customers_email_idx ON customers (tenant_id, lower(email)) WHERE email <> '';
CREATE INDEX customers_recent_idx ON customers (tenant_id, updated_at DESC);

CREATE TABLE tickets (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  number int NOT NULL,   -- what people call it: 1, 2, 3 in each workspace
  customer_id uuid NOT NULL,
  subject text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'waiting', 'solved')),   -- waiting: for the customer
  priority text NOT NULL DEFAULT 'normal' CHECK (priority IN ('low', 'normal', 'high')),
  assignee_id uuid,
  request_id uuid REFERENCES payment_requests(id) ON DELETE SET NULL,   -- the payment that it is about
  created_by uuid,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  solved_at timestamptz,
  UNIQUE (tenant_id, number),
  UNIQUE (id, tenant_id),
  FOREIGN KEY (customer_id, tenant_id) REFERENCES customers (id, tenant_id) ON DELETE CASCADE,
  FOREIGN KEY (assignee_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (assignee_id),
  FOREIGN KEY (created_by, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (created_by)
);
CREATE INDEX tickets_open_idx ON tickets (tenant_id, status, updated_at DESC);
CREATE INDEX tickets_customer_idx ON tickets (customer_id);

CREATE TABLE ticket_messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL,
  ticket_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('customer', 'reply', 'note', 'change')),
  text text NOT NULL,
  member_id uuid REFERENCES members(id) ON DELETE SET NULL,   -- who wrote it, or who said yes to it
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  by_agent text,                                              -- the agent's name then
  approval_id uuid REFERENCES approvals(id) ON DELETE SET NULL,
  sent_at timestamptz,   -- a person sent it, from their own mail
  created_at timestamptz NOT NULL DEFAULT clock_timestamp(),
  FOREIGN KEY (ticket_id, tenant_id) REFERENCES tickets (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX ticket_messages_idx ON ticket_messages (ticket_id, created_at);

-- A lower price for one customer. There is none without a manager's yes: the approval is part of the row.
CREATE TABLE discounts (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL,
  percent numeric(5,2) NOT NULL CHECK (percent > 0 AND percent <= 100),
  what text NOT NULL,
  why text NOT NULL,
  until date NOT NULL,
  asked_by uuid REFERENCES members(id) ON DELETE SET NULL,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  approval_id uuid NOT NULL UNIQUE REFERENCES approvals(id) ON DELETE CASCADE,
  decided_by uuid REFERENCES members(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  FOREIGN KEY (customer_id, tenant_id) REFERENCES customers (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX discounts_customer_idx ON discounts (customer_id, until);

-- ------------------------------------------------------------ tasks for people
-- "todos" and not "tasks", because a task is already something that an agent does in the background.
CREATE TABLE todos (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  title text NOT NULL,
  notes text NOT NULL DEFAULT '',
  assignee_id uuid,      -- NULL: nobody yet
  given_by uuid,
  due date,
  state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'doing', 'done')),
  just_me boolean NOT NULL DEFAULT false,   -- a note to oneself: no colleague sees it
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  approval_id uuid REFERENCES approvals(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  done_at timestamptz,
  CHECK (NOT just_me OR given_by IS NULL OR assignee_id IS NULL OR assignee_id = given_by),
  FOREIGN KEY (assignee_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (assignee_id),
  FOREIGN KEY (given_by, tenant_id) REFERENCES members (id, tenant_id) ON DELETE SET NULL (given_by)
);
CREATE INDEX todos_person_idx ON todos (assignee_id, state, due);
CREATE INDEX todos_recent_idx ON todos (tenant_id, updated_at DESC);

-- ------------------------------------------------------------ leave
ALTER TABLE tenants ADD COLUMN leave_days int NOT NULL DEFAULT 24 CHECK (leave_days BETWEEN 0 AND 366);
GRANT UPDATE (leave_days) ON tenants TO app_guard;
CREATE TABLE leave_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('holiday', 'sick', 'other')),
  first_day date NOT NULL,
  last_day date NOT NULL,
  days int NOT NULL,     -- Monday to Friday
  reason text NOT NULL DEFAULT '',
  state text NOT NULL DEFAULT 'waiting' CHECK (state IN ('waiting', 'approved', 'refused', 'cancelled')),
  decided_by uuid REFERENCES members(id) ON DELETE SET NULL,
  decided_at timestamptz,
  note text,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (last_day >= first_day AND last_day - first_day < 366),
  CHECK (state NOT IN ('approved', 'refused') OR decided_at IS NOT NULL),
  FOREIGN KEY (member_id, tenant_id) REFERENCES members (id, tenant_id) ON DELETE CASCADE
);
CREATE INDEX leave_person_idx ON leave_requests (member_id, first_day);
CREATE INDEX leave_open_idx ON leave_requests (tenant_id, state, last_day);

-- ------------------------------------------------------------ who may touch what
DO $$
DECLARE r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['documents', 'document_files', 'document_pieces', 'customers', 'tickets', 'ticket_messages', 'discounts',
                           'todos', 'leave_requests'] LOOP
    EXECUTE format('ALTER TABLE %I ENABLE ROW LEVEL SECURITY', r);
    EXECUTE format('CREATE POLICY api_own_workspace ON %I TO app_api USING (tenant_id = (SELECT current_member_tenant())) '
                   'WITH CHECK (tenant_id = (SELECT current_member_tenant()))', r);
    EXECUTE format('CREATE POLICY service_workspace ON %I TO app_worker, app_guard USING (service_sees(tenant_id)) '
                   'WITH CHECK (service_sees(tenant_id))', r);
  END LOOP;
END $$;
-- The worker talks to the AI and reads files from outside, so it gets the documents and none of the records.
GRANT SELECT, UPDATE (pages, state, problem) ON documents TO app_worker;
GRANT SELECT, DELETE, UPDATE (attempts, taken_at) ON document_files TO app_worker;
GRANT SELECT, INSERT, DELETE, UPDATE (embedding, embedded_by) ON document_pieces TO app_worker;
GRANT SELECT, INSERT, DELETE, UPDATE (title, kind, file_name, size_bytes, version, state, problem, uploaded_by, updated_at) ON documents TO app_api;
GRANT INSERT, DELETE, SELECT (document_id, tenant_id) ON document_files TO app_api;
GRANT SELECT (id, tenant_id, document_id, page, seq, heading, content, search) ON document_pieces TO app_api;
GRANT SELECT, INSERT, UPDATE ON customers, tickets, todos TO app_api;
GRANT DELETE ON customers, todos TO app_api;
GRANT SELECT, INSERT, UPDATE (sent_at) ON ticket_messages TO app_api;
GRANT SELECT ON discounts TO app_api;
GRANT SELECT, INSERT, UPDATE (state) ON leave_requests TO app_api;
GRANT SELECT ON documents, document_files, document_pieces TO app_guard;
GRANT SELECT, INSERT, UPDATE ON customers, tickets, todos, leave_requests TO app_guard;
GRANT SELECT, INSERT ON ticket_messages, discounts TO app_guard;

-- What an agent writes to a customer has a person's yes behind it. The database checks it, whichever program asks.
CREATE FUNCTION reply_has_yes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NEW.kind = 'reply' AND NEW.by_agent IS NOT NULL AND NOT EXISTS (
       SELECT 1 FROM approvals a WHERE a.id = NEW.approval_id AND a.tenant_id = NEW.tenant_id AND a.status = 'allowed'
         AND a.tool_name = 'reply_to_ticket') THEN
    RAISE EXCEPTION 'a reply that an agent wrote needs a person''s yes';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER reply_has_yes BEFORE INSERT ON ticket_messages FOR EACH ROW EXECUTE FUNCTION reply_has_yes();
CREATE FUNCTION discount_has_yes() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM approvals a WHERE a.id = NEW.approval_id AND a.tenant_id = NEW.tenant_id AND a.status = 'allowed'
                 AND a.tool_name = 'offer_discount' AND a.for_manager AND a.decided_by = NEW.decided_by) THEN
    RAISE EXCEPTION 'a discount needs a manager''s yes';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER discount_has_yes BEFORE INSERT ON discounts FOR EACH ROW EXECUTE FUNCTION discount_has_yes();

-- Walls between colleagues, as in 0008: a note to oneself, and why somebody is away. They hold for admins and owners too.
CREATE POLICY only_mine ON todos AS RESTRICTIVE TO app_api
  USING (NOT just_me OR given_by = (SELECT me()) OR assignee_id = (SELECT me()));
CREATE POLICY only_mine ON leave_requests AS RESTRICTIVE TO app_api USING (member_id = (SELECT me()))
  WITH CHECK (member_id = (SELECT me()));
-- People ask for leave and take a request back. That somebody said yes is written by the guard, which looks who may.
CREATE FUNCTION leave_from_api() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF current_user = 'app_api' AND NOT (CASE TG_OP WHEN 'INSERT' THEN NEW.state = 'waiting' AND NEW.decided_by IS NULL AND NEW.decided_at IS NULL
                                       ELSE NEW.state = 'cancelled' END) THEN
    RAISE EXCEPTION 'leave is approved by a manager';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER leave_from_api BEFORE INSERT OR UPDATE ON leave_requests FOR EACH ROW EXECUTE FUNCTION leave_from_api();

-- Who is away, for everybody to plan with: the days, and never the kind or the reason.
CREATE FUNCTION who_is_away(from_day date, to_day date) RETURNS TABLE (member_id uuid, first_day date, last_day date)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT l.member_id, l.first_day, l.last_day FROM leave_requests l
  WHERE l.state = 'approved' AND l.last_day >= from_day AND l.first_day <= to_day
    AND l.tenant_id = current_member_tenant()
$$;
CREATE FUNCTION on_leave(person uuid) RETURNS boolean
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT EXISTS (SELECT 1 FROM leave_requests l JOIN tenants t ON t.id = l.tenant_id WHERE l.member_id = person AND l.state = 'approved'
    AND (now() AT TIME ZONE t.timezone)::date BETWEEN l.first_day AND l.last_day)
$$;
REVOKE ALL ON FUNCTION who_is_away(date, date), on_leave(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION who_is_away(date, date) TO app_api;
GRANT EXECUTE ON FUNCTION on_leave(uuid) TO app_api, app_worker, app_guard;

-- As in 0008, and now a manager on approved leave is away as well, so the stand-in answers without anybody remembering to say so.
CREATE OR REPLACE FUNCTION deciders(person uuid) RETURNS TABLE (member_id uuid)
LANGUAGE sql STABLE AS $$
  WITH me AS (SELECT * FROM members WHERE id = person),
  others AS (SELECT m.id, m.role, coalesce(m.away_until, '-infinity') < now() AND NOT on_leave(m.id) AS here
             FROM members m JOIN me ON me.tenant_id = m.tenant_id
             WHERE m.status = 'active' AND m.subject IS NOT NULL AND m.id <> me.id),
  ladder AS (
    SELECT o.id, 1 AS step FROM me JOIN teams t ON t.id = me.team_id JOIN others o ON o.id = t.manager_id AND o.here
    UNION ALL SELECT o.id, 2 FROM me JOIN teams t ON t.id = me.team_id JOIN others o ON o.id = t.stand_in_id AND o.here
    UNION ALL SELECT o.id, 3 FROM others o WHERE o.here AND o.role IN ('admin', 'owner')
    UNION ALL SELECT o.id, 4 FROM others o WHERE o.role IN ('admin', 'owner')
    UNION ALL SELECT me.id, 5 FROM me WHERE me.role = 'owner')
  SELECT DISTINCT id FROM ladder WHERE step = (SELECT min(step) FROM ladder)
$$;

-- A line in a colleague's inbox when somebody gives them a task or asks them for leave. The api cannot write into
-- another person's inbox itself.
CREATE FUNCTION tell(person uuid, words text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE t uuid := current_member_tenant(); n uuid;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM members m WHERE m.id = person AND m.tenant_id = t AND m.status = 'active') THEN
    RETURN;
  END IF;
  INSERT INTO notifications (tenant_id, member_id, kind, body) VALUES (t, person, 'update', left(words, 1000)) RETURNING id INTO n;
  INSERT INTO outbox (tenant_id, topic, payload) VALUES (t, 'notification', jsonb_build_object('notification_id', n));
END $$;
CREATE FUNCTION ask_deciders(words text) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE d uuid; n int := 0;
BEGIN
  FOR d IN SELECT member_id FROM deciders((SELECT me())) LOOP
    PERFORM tell(d, words); n := n + 1;
  END LOOP;
  RETURN n;
END $$;
REVOKE ALL ON FUNCTION tell(uuid, text), ask_deciders(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION tell(uuid, text), ask_deciders(text) TO app_api;

-- ------------------------------------------------------------ agents
ALTER TABLE agent_limits ADD COLUMN asks text[];   -- tools for which a person says yes every time, whatever else is set
ALTER TABLE agents ADD COLUMN about text NOT NULL DEFAULT '';   -- one line for people, and for the agents that hand work out
GRANT INSERT (about), UPDATE (about) ON agents TO app_api;
-- Where an answer comes from: the pages it names, each one looked up among those that the work really read.
ALTER TABLE messages ADD COLUMN sources jsonb;
