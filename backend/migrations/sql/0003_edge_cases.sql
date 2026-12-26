-- Found by testing what goes wrong: lost wake-ups, late answers, days that start at the wrong hour, refunds.

-- A session that should be working but has not been looked at for a while is woken again (queue/leases.py).
ALTER TABLE sessions ADD COLUMN woken_at timestamptz;
CREATE INDEX sessions_open_idx ON sessions (woken_at) WHERE status IN ('running', 'waiting');
GRANT UPDATE (woken_at) ON sessions TO app_api, app_worker;
GRANT UPDATE (woken_at, status) ON sessions TO app_guard;

-- Nobody is waiting for this tool call any more: the work was stopped, or the call already has a result.
CREATE FUNCTION call_closed(s uuid, c text) RETURNS boolean
LANGUAGE sql STABLE AS $$
  SELECT EXISTS (SELECT 1 FROM sessions x WHERE x.id = s AND x.status IN ('cancelled', 'failed'))
      OR EXISTS (SELECT 1 FROM events e WHERE e.session_id = s AND e.type = 'tool_result' AND e.payload->>'call_id' = c)
$$;

-- An archived agent gives its name back.
ALTER TABLE agents DROP CONSTRAINT agents_tenant_id_name_key;
-- 0.1 told "Ledger" and "ledger" apart. From now on they are one name, so the later ones get a mark.
UPDATE agents a SET name = left(a.name, 50) || ' ' || left(a.id::text, 8)
WHERE EXISTS (SELECT 1 FROM agents b WHERE b.tenant_id = a.tenant_id AND lower(b.name) = lower(a.name)
              AND (b.created_at, b.id) < (a.created_at, a.id));
CREATE UNIQUE INDEX agents_name_idx ON agents (tenant_id, lower(name)) WHERE status <> 'archived';

-- Daily and monthly limits follow the workspace's own clock, not London's.
ALTER TABLE tenants ADD COLUMN timezone text NOT NULL DEFAULT 'UTC';
GRANT UPDATE (timezone) ON tenants TO app_api, app_guard;
GRANT UPDATE (timezone) ON members TO app_guard;
CREATE FUNCTION period_start(unit text, t uuid) RETURNS timestamptz
LANGUAGE sql STABLE AS $$ SELECT date_trunc(unit, now(), timezone) FROM tenants WHERE id = t $$;

-- Money given back to a customer. The id is also the idempotency key and the receipt sent to Razorpay.
CREATE TABLE refunds (
  id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  request_id uuid NOT NULL REFERENCES payment_requests(id),
  amount_minor bigint NOT NULL CHECK (amount_minor > 0),
  reason text NOT NULL,
  status text NOT NULL DEFAULT 'sending' CHECK (status IN ('sending', 'unknown', 'pending', 'processed', 'failed')),
  external_id text,
  approval_id uuid UNIQUE REFERENCES approvals(id),  -- when an agent asked for it
  decided_by uuid REFERENCES members(id) ON DELETE SET NULL,  -- NULL: made in Razorpay's own dashboard
  error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX refunds_external_idx ON refunds (request_id, external_id) WHERE external_id IS NOT NULL;
CREATE INDEX refunds_open_idx ON refunds (updated_at) WHERE status IN ('sending', 'unknown', 'pending');
ALTER TABLE refunds ENABLE ROW LEVEL SECURITY;
CREATE POLICY service_workspace ON refunds TO app_guard USING (service_sees(tenant_id)) WITH CHECK (service_sees(tenant_id));
GRANT SELECT, INSERT, UPDATE ON refunds TO app_guard;

-- Lists: rows an agent collects, such as leads. The key makes sure the same thing is kept once.
CREATE TABLE list_rows (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  list text NOT NULL,
  key text NOT NULL,
  data jsonb NOT NULL,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (member_id, list, key)
);
ALTER TABLE list_rows ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_own_workspace ON list_rows TO app_api USING (tenant_id = (SELECT current_member_tenant()));
CREATE POLICY service_workspace ON list_rows TO app_worker, app_guard USING (service_sees(tenant_id)) WITH CHECK (service_sees(tenant_id));
GRANT SELECT, DELETE ON list_rows TO app_api;
GRANT SELECT, INSERT, UPDATE ON list_rows TO app_worker;
GRANT SELECT ON list_rows TO app_guard;

-- The worker says so when the day's AI budget is nearly gone.
GRANT SELECT, INSERT ON alerts TO app_worker;
