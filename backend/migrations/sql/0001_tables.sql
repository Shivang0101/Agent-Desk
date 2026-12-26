-- Tables. Everything that belongs to a workspace carries tenant_id; 0002 turns on row-level security.

-- ------------------------------------------------------------ workspaces and people
CREATE TABLE tenants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name text NOT NULL,
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'stopped')),
  trusted_hosts text[] NOT NULL DEFAULT '{}',
  daily_cost_limit_usd numeric(12, 4),
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE members (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  display_name text NOT NULL,
  email text,
  role text NOT NULL DEFAULT 'member' CHECK (role IN ('viewer', 'member', 'admin', 'owner')),
  subject text,  -- the login behind this member; only the guard may set it
  timezone text NOT NULL DEFAULT 'UTC',
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'removed')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, subject)
);
CREATE INDEX members_subject_idx ON members (subject) WHERE subject IS NOT NULL;

CREATE TABLE invites (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  code_hash text NOT NULL UNIQUE,
  makes_approver boolean NOT NULL DEFAULT false,
  created_by uuid,
  expires_at timestamptz NOT NULL,
  used_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- The people who may approve a payment. Only the guard writes here.
CREATE TABLE approvers (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  added_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, member_id)
);

CREATE TABLE api_keys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  name text NOT NULL,
  prefix text NOT NULL UNIQUE,
  key_hash text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  last_used_at timestamptz,
  revoked_at timestamptz
);

-- ------------------------------------------------------------ agents
CREATE TABLE agents (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  owner_member_id uuid REFERENCES members(id) ON DELETE SET NULL,
  name text NOT NULL,
  instructions text NOT NULL DEFAULT '',
  model_overrides jsonb NOT NULL DEFAULT '{}',
  auto_review boolean NOT NULL DEFAULT true,
  visibility text NOT NULL DEFAULT 'private' CHECK (visibility IN ('private', 'workspace')),
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'paused', 'archived')),
  paused_reason text,
  max_concurrency int NOT NULL DEFAULT 3 CHECK (max_concurrency BETWEEN 1 AND 50),
  version int NOT NULL DEFAULT 1,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name)
);

CREATE TABLE agent_versions (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  version int NOT NULL,
  instructions text NOT NULL,
  config jsonb NOT NULL DEFAULT '{}',
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (agent_id, version)
);

CREATE TABLE agent_access (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  role text NOT NULL CHECK (role IN ('manager', 'collaborator')),
  PRIMARY KEY (agent_id, member_id)
);

-- ------------------------------------------------------------ conversations
CREATE TABLE threads (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  created_by uuid REFERENCES members(id) ON DELETE SET NULL,
  -- shared threads (Slack channels) may only use the workspace's own connector accounts
  surface text NOT NULL DEFAULT 'private' CHECK (surface IN ('private', 'shared')),
  channel text NOT NULL DEFAULT 'web' CHECK (channel IN ('web', 'slack')),
  external_ref text,
  title text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, channel, external_ref)
);
CREATE INDEX threads_member_idx ON threads (created_by, updated_at DESC);

CREATE TABLE messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  thread_id uuid NOT NULL REFERENCES threads(id) ON DELETE CASCADE,
  author_kind text NOT NULL CHECK (author_kind IN ('member', 'agent')),
  author_id uuid,
  content text NOT NULL,
  session_id uuid,
  created_at timestamptz NOT NULL DEFAULT clock_timestamp()
);
CREATE INDEX messages_thread_idx ON messages (thread_id, created_at);

-- ------------------------------------------------------------ the session log
CREATE TABLE schedules (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  name text NOT NULL,
  cron text NOT NULL,
  timezone text NOT NULL DEFAULT 'UTC',
  prompt text NOT NULL,
  enabled boolean NOT NULL DEFAULT true,
  next_run_at timestamptz,
  last_run_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (agent_id, name)
);
CREATE INDEX schedules_due_idx ON schedules (next_run_at) WHERE enabled;

CREATE TABLE sessions (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('chat', 'task', 'subagent', 'scheduled')),
  status text NOT NULL DEFAULT 'idle' CHECK (status IN ('idle', 'running', 'waiting', 'done', 'failed', 'cancelled')),
  thread_id uuid REFERENCES threads(id) ON DELETE SET NULL,
  requested_by uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,  -- whose consent and accounts apply
  surface text NOT NULL DEFAULT 'private' CHECK (surface IN ('private', 'shared')),
  parent_id uuid REFERENCES sessions(id) ON DELETE CASCADE,
  root_id uuid NOT NULL,
  schedule_id uuid REFERENCES schedules(id) ON DELETE SET NULL,
  depth smallint NOT NULL DEFAULT 0,
  chain_id uuid NOT NULL,       -- every session started by agents asking agents shares one chain
  hop smallint NOT NULL DEFAULT 0,
  title text,
  options jsonb NOT NULL DEFAULT '{}',
  unattended boolean NOT NULL DEFAULT false,
  tainted boolean NOT NULL DEFAULT false,  -- has read private data; only the guard sets it
  last_seq bigint NOT NULL DEFAULT 0,
  -- one worker at a time: the lease token must match on every write a worker makes
  lease_token uuid,
  lease_until timestamptz,
  dirty boolean NOT NULL DEFAULT false,    -- something new arrived while a worker held the lease
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  finished_at timestamptz
);
CREATE INDEX sessions_agent_idx ON sessions (agent_id, updated_at DESC);
CREATE INDEX sessions_thread_idx ON sessions (thread_id, kind);
CREATE INDEX sessions_parent_idx ON sessions (parent_id);
CREATE INDEX sessions_chain_idx ON sessions (chain_id);
CREATE INDEX sessions_lease_idx ON sessions (agent_id, lease_until) WHERE lease_token IS NOT NULL;

-- Append-only. Any worker can resume a session by replaying this.
CREATE TABLE events (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  seq bigint NOT NULL,
  type text NOT NULL,
  payload jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (session_id, seq)
);

-- ------------------------------------------------------------ the guard: rules, consent, decisions
CREATE TABLE policy_rules (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  scope text NOT NULL CHECK (scope IN ('admin', 'member')),
  locked boolean NOT NULL DEFAULT false,
  member_id uuid REFERENCES members(id) ON DELETE CASCADE,
  agent_id uuid REFERENCES agents(id) ON DELETE CASCADE,
  tool_pattern text NOT NULL DEFAULT '*',
  risk text,
  effect text NOT NULL CHECK (effect IN ('allow', 'ask', 'deny')),
  note text,
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now(),
  CHECK (scope = 'admin' OR (NOT locked AND member_id IS NOT NULL))
);

CREATE TABLE approvals (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  call_id text NOT NULL,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  requested_by uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  kind text NOT NULL DEFAULT 'action' CHECK (kind IN ('action', 'payment')),
  tool_name text NOT NULL,
  args jsonb NOT NULL DEFAULT '{}',
  digest text NOT NULL,          -- fingerprint of exactly what the approver is shown
  risk text NOT NULL,
  destination text NOT NULL DEFAULT '*',
  summary text NOT NULL,
  reason text NOT NULL DEFAULT '',  -- why the guard asks
  warning text,
  reviewer jsonb,
  amount_minor bigint,
  currency text,
  scopes_offered text[] NOT NULL DEFAULT '{once}',
  status text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'allowed', 'denied', 'expired')),
  decided_scope text,
  note text,
  decided_by uuid REFERENCES members(id) ON DELETE SET NULL,
  decided_at timestamptz,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, call_id)
);
CREATE INDEX approvals_waiting_idx ON approvals (tenant_id, created_at DESC) WHERE status = 'waiting';

-- Consent that reaches further than one call, given on an approval card.
CREATE TABLE grants (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  tool_name text NOT NULL,
  destination text NOT NULL,
  scope text NOT NULL CHECK (scope IN ('session', 'task', 'schedule', 'hours', 'always')),
  session_id uuid,
  root_session_id uuid,
  schedule_id uuid,
  approval_id uuid REFERENCES approvals(id) ON DELETE SET NULL,
  expires_at timestamptz,
  revoked_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX grants_lookup_idx ON grants (agent_id, member_id) WHERE revoked_at IS NULL;

-- One row per tool call the guard judged. Nothing with credentials runs without an allow here.
CREATE TABLE decisions (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  session_id uuid NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
  call_id text NOT NULL,
  tool_name text NOT NULL,
  args_hash text NOT NULL,
  effect text NOT NULL,
  source text NOT NULL,
  reason text NOT NULL DEFAULT '',
  approval_id uuid REFERENCES approvals(id) ON DELETE SET NULL,
  exec_state text NOT NULL DEFAULT 'new' CHECK (exec_state IN ('new', 'running', 'done')),
  exec_started_at timestamptz,
  result jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (session_id, call_id)
);
CREATE INDEX decisions_denied_idx ON decisions (tenant_id, created_at) WHERE effect = 'deny';

CREATE TABLE alerts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid REFERENCES agents(id) ON DELETE CASCADE,
  session_id uuid,
  kind text NOT NULL,
  detail text NOT NULL,
  acknowledged_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);

-- ------------------------------------------------------------ connectors and secrets
CREATE TABLE connector_installs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  connector_key text NOT NULL,
  label text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('personal', 'workspace')),
  owner_member_id uuid REFERENCES members(id) ON DELETE CASCADE,
  mcp_url text NOT NULL,
  auth_kind text NOT NULL CHECK (auth_kind IN ('oauth', 'token', 'none')),
  status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'active', 'error')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, label),
  CHECK (kind = 'workspace' OR owner_member_id IS NOT NULL)
);

-- personal: each person's own account, private chats only. workspace: one shared account.
CREATE TABLE agent_connectors (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  connector_key text NOT NULL,
  mode text NOT NULL CHECK (mode IN ('personal', 'workspace')),
  install_id uuid REFERENCES connector_installs(id) ON DELETE CASCADE,
  tool_allowlist text[] NOT NULL DEFAULT '{}',
  PRIMARY KEY (agent_id, connector_key)
);

-- Envelope-encrypted. Only the guard's database role can read this table.
CREATE TABLE vault_secrets (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  owner_kind text NOT NULL CHECK (owner_kind IN ('connector', 'slack', 'payment_account')),
  owner_id uuid NOT NULL,
  name text NOT NULL,
  ciphertext bytea NOT NULL,
  wrapped_key bytea NOT NULL,
  key_id text NOT NULL,
  expires_at timestamptz,
  updated_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (tenant_id, owner_kind, owner_id, name)
);

-- One row per OAuth sign-in in progress; deleted when it is used.
CREATE TABLE oauth_states (
  state_hash text PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  install_id uuid NOT NULL REFERENCES connector_installs(id) ON DELETE CASCADE,
  verifier text NOT NULL,
  expires_at timestamptz NOT NULL
);

-- ------------------------------------------------------------ Slack
CREATE TABLE slack_links (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  team_id text NOT NULL UNIQUE,
  default_agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE member_identities (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  slack_user_id text NOT NULL,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  PRIMARY KEY (tenant_id, slack_user_id)
);

CREATE TABLE link_codes (
  code_hash text PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  expires_at timestamptz NOT NULL
);

-- ------------------------------------------------------------ payments
CREATE TABLE payment_accounts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('razorpayx', 'razorpay', 'simulated')),  -- payouts, checkout, local demo
  label text NOT NULL,
  key_id text,                 -- public half of the key; the secret half is in the vault
  account_number text,         -- RazorpayX only
  status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'disabled')),
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, label)
);

-- People and businesses an agent may pay. Added by an approver, never by an agent.
CREATE TABLE payees (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  account_id uuid NOT NULL REFERENCES payment_accounts(id) ON DELETE CASCADE,
  name text NOT NULL,
  fund_account_id text NOT NULL,
  mode text NOT NULL DEFAULT 'IMPS' CHECK (mode IN ('UPI', 'IMPS', 'NEFT', 'RTGS')),
  created_by uuid,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX payees_name_idx ON payees (tenant_id, lower(name));

CREATE TABLE payment_limits (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid REFERENCES agents(id) ON DELETE CASCADE,  -- NULL = the whole workspace together
  currency text NOT NULL,
  per_payment_minor bigint NOT NULL CHECK (per_payment_minor > 0),
  daily_minor bigint NOT NULL CHECK (daily_minor > 0),
  monthly_minor bigint NOT NULL CHECK (monthly_minor > 0),
  UNIQUE NULLS NOT DISTINCT (tenant_id, agent_id, currency)
);

CREATE TABLE payouts (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),  -- also the idempotency key sent to RazorpayX
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid REFERENCES agents(id) ON DELETE SET NULL,
  session_id uuid NOT NULL,
  call_id text NOT NULL,
  approval_id uuid NOT NULL UNIQUE REFERENCES approvals(id),  -- one approval can pay once
  account_id uuid NOT NULL REFERENCES payment_accounts(id),
  payee_id uuid NOT NULL REFERENCES payees(id),
  amount_minor bigint NOT NULL CHECK (amount_minor > 0),
  currency text NOT NULL,
  purpose text NOT NULL,
  -- unknown: we asked and never heard back. It still counts against limits until it is settled.
  status text NOT NULL DEFAULT 'sending'
    CHECK (status IN ('sending', 'unknown', 'processing', 'processed', 'failed', 'reversed')),
  external_id text,
  request jsonb NOT NULL,      -- the exact body, so a retry sends the same one
  error text,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, call_id)
);
CREATE INDEX payouts_spend_idx ON payouts (tenant_id, currency, created_at);
CREATE INDEX payouts_open_idx ON payouts (updated_at) WHERE status IN ('sending', 'unknown', 'processing');
CREATE UNIQUE INDEX payouts_external_idx ON payouts (account_id, external_id) WHERE external_id IS NOT NULL;

-- Money coming in: one request, one amount, one public pay page.
CREATE TABLE payment_requests (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  account_id uuid NOT NULL REFERENCES payment_accounts(id),
  session_id uuid,
  call_id text,
  created_by uuid REFERENCES members(id) ON DELETE SET NULL,
  token text NOT NULL UNIQUE,
  customer_name text NOT NULL,
  description text NOT NULL,
  amount_minor bigint NOT NULL CHECK (amount_minor > 0),
  currency text NOT NULL,
  status text NOT NULL DEFAULT 'open' CHECK (status IN ('open', 'verifying', 'paid', 'cancelled')),
  order_id text,
  payment_id text,
  paid_via text CHECK (paid_via IN ('signature', 'webhook', 'check')),
  paid_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (session_id, call_id)
);
CREATE UNIQUE INDEX payment_requests_order_idx ON payment_requests (account_id, order_id) WHERE order_id IS NOT NULL;

-- ------------------------------------------------------------ skills and memory
CREATE TABLE skills (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  name text NOT NULL,
  description text NOT NULL,
  body text NOT NULL,
  version int NOT NULL DEFAULT 1,
  updated_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (tenant_id, name)
);

CREATE TABLE skill_versions (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  skill_id uuid NOT NULL REFERENCES skills(id) ON DELETE CASCADE,
  version int NOT NULL,
  body text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (skill_id, version)
);

-- What an agent remembers about one person. Never shown in anyone else's sessions.
CREATE TABLE memories (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid NOT NULL REFERENCES agents(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  content text NOT NULL,
  embedding vector(1536),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX memories_lookup_idx ON memories (agent_id, member_id, created_at DESC);

-- ------------------------------------------------------------ operations
CREATE TABLE notifications (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('approval', 'task_done', 'update', 'alert', 'payment')),
  ref_id uuid,
  agent_id uuid,
  body text NOT NULL,
  read_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX notifications_member_idx ON notifications (member_id, created_at DESC);

CREATE TABLE usage_events (
  id bigserial PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  agent_id uuid,
  session_id uuid,
  kind text NOT NULL CHECK (kind IN ('model', 'review')),
  model text NOT NULL,
  tokens_in bigint NOT NULL DEFAULT 0,
  tokens_out bigint NOT NULL DEFAULT 0,
  tokens_cached bigint NOT NULL DEFAULT 0,
  cost_usd numeric(12, 6) NOT NULL DEFAULT 0,
  price_known boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX usage_day_idx ON usage_events (tenant_id, created_at);

CREATE TABLE audit_log (
  id bigserial PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  actor_id uuid,          -- NULL = the system itself
  action text NOT NULL,
  target_id text,
  detail jsonb NOT NULL DEFAULT '{}',
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX audit_time_idx ON audit_log (tenant_id, created_at DESC);

-- Work to hand to the queue, written in the same transaction as the change that caused it.
CREATE TABLE outbox (
  id bigserial PRIMARY KEY,
  tenant_id uuid REFERENCES tenants(id) ON DELETE CASCADE,
  topic text NOT NULL,
  payload jsonb NOT NULL,
  delay_seconds int NOT NULL DEFAULT 0 CHECK (delay_seconds BETWEEN 0 AND 900),
  attempts int NOT NULL DEFAULT 0,
  next_try_at timestamptz NOT NULL DEFAULT now(),
  last_error text,
  published_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX outbox_pending_idx ON outbox (id) WHERE published_at IS NULL;

-- Every webhook delivery we accepted, by the sender's own event id, so a repeat does nothing.
CREATE TABLE webhook_events (
  source text NOT NULL,        -- 'slack' or 'razorpay:<account id>'
  event_id text NOT NULL,
  received_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (source, event_id)
);

CREATE TABLE idempotency_keys (
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,
  key text NOT NULL,
  request_hash text NOT NULL,
  status_code int,
  response jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (member_id, key)
);
