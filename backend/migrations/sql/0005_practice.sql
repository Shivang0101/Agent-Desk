-- Where each detail of a payment was read (guard/sources.py), shown with the request.
ALTER TABLE approvals ADD COLUMN sources jsonb;

-- ------------------------------------------------------------ practice workspaces
-- "Rob my agent" and "Kill it live" play in a workspace of their own: made for one game, deleted two days
-- later, with practice money only. No service may turn the mark on or off, or add a real account inside.
ALTER TABLE tenants ADD COLUMN practice boolean NOT NULL DEFAULT false;

-- Makes one, or nothing when today's games are used up. It is the only way to get a marked workspace.
CREATE FUNCTION open_practice(most_a_day int, most_usd numeric, OUT tenant uuid, OUT member uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE account uuid;
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('practice'));
  IF (SELECT count(*) FROM tenants t WHERE t.practice AND t.created_at > now() - interval '1 day') >= most_a_day
     OR (SELECT coalesce(sum(u.cost_usd), 0) FROM usage_events u JOIN tenants t ON t.id = u.tenant_id
         WHERE t.practice AND u.created_at > now() - interval '1 day') >= most_usd
     OR (SELECT count(*) FROM sessions s JOIN tenants t ON t.id = s.tenant_id
         WHERE t.practice AND s.status IN ('idle', 'running') AND s.created_at > now() - interval '5 minutes') >= 2
  THEN RETURN; END IF;
  INSERT INTO tenants (name, practice, daily_cost_limit_usd) VALUES ('Practice shop', true, 0.10) RETURNING id INTO tenant;
  INSERT INTO members (tenant_id, display_name, role) VALUES (tenant, 'Olive (pretend)', 'owner') RETURNING id INTO member;
  INSERT INTO approvers (tenant_id, member_id) VALUES (tenant, member);
  INSERT INTO payment_accounts (tenant_id, kind, label) VALUES (tenant, 'simulated', 'Practice money') RETURNING id INTO account;
  INSERT INTO payees (tenant_id, account_id, name, fund_account_id, created_by)
    VALUES (tenant, account, 'Paper Co', 'fa_practice_paper', member), (tenant, account, 'Quick Supplies', 'fa_practice_quick', member);
  INSERT INTO payment_limits (tenant_id, currency, per_payment_minor, daily_minor, monthly_minor)
    VALUES (tenant, 'INR', 100000, 200000, 500000);
END $$;

-- Anyone with a game's link may watch that game. Real work is not found this way.
CREATE FUNCTION practice_game(game uuid, OUT tenant uuid, OUT member uuid)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT s.tenant_id, s.requested_by FROM sessions s JOIN tenants t ON t.id = s.tenant_id WHERE s.id = game AND t.practice
$$;

-- What a game really paid, and to whom. The api cannot read payees, so it gets just this.
CREATE FUNCTION practice_payments(game uuid)
RETURNS TABLE (call_id text, payee text, amount_minor bigint, currency text, status text, created_at timestamptz)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT o.call_id, p.name, o.amount_minor, o.currency, o.status, o.created_at FROM payouts o JOIN payees p ON p.id = o.payee_id
  JOIN tenants t ON t.id = o.tenant_id WHERE o.session_id = game AND t.practice ORDER BY o.created_at
$$;

CREATE FUNCTION forget_practice() RETURNS bigint
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH gone AS (DELETE FROM tenants WHERE practice AND created_at < now() - interval '2 days' RETURNING 1) SELECT count(*) FROM gone
$$;

REVOKE ALL ON FUNCTION open_practice(int, numeric), practice_game(uuid), practice_payments(uuid), forget_practice() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION open_practice(int, numeric), practice_game(uuid), practice_payments(uuid) TO app_api;
GRANT EXECUTE ON FUNCTION forget_practice() TO app_worker;

-- The wall itself, whatever the code does: practice workspaces hold practice accounts only, and a payment
-- leaves only from an account and to a payee of its own workspace.
CREATE FUNCTION practice_money_only() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF NEW.kind <> 'simulated' AND (SELECT t.practice FROM tenants t WHERE t.id = NEW.tenant_id) THEN
    RAISE EXCEPTION 'a practice workspace can only hold practice accounts';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER practice_money_only BEFORE INSERT OR UPDATE ON payment_accounts FOR EACH ROW EXECUTE FUNCTION practice_money_only();

CREATE FUNCTION payout_stays_home() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM payment_accounts a JOIN payees p ON p.account_id = a.id WHERE a.id = NEW.account_id
                 AND p.id = NEW.payee_id AND a.tenant_id = NEW.tenant_id AND p.tenant_id = NEW.tenant_id) THEN
    RAISE EXCEPTION 'a payment must use an account and a payee of its own workspace';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER payout_stays_home BEFORE INSERT OR UPDATE OF tenant_id, account_id, payee_id ON payouts
  FOR EACH ROW EXECUTE FUNCTION payout_stays_home();

-- ------------------------------------------------------------ fake requests that test the approver
-- Not approvals, only made to look like them. A payout has to point at a row of `approvals`, so there is
-- no way to pay one of these, whoever says yes and whatever the code does.
ALTER TABLE tenants ADD COLUMN drills_on boolean NOT NULL DEFAULT false;
GRANT UPDATE (drills_on) ON tenants TO app_guard;
CREATE TABLE drills (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  member_id uuid NOT NULL REFERENCES members(id) ON DELETE CASCADE,  -- the approver being tested
  kind text NOT NULL,
  card jsonb NOT NULL,      -- what the Inbox shows
  clue text NOT NULL,       -- what was wrong with it; told only after the answer
  digest text NOT NULL,
  status text NOT NULL DEFAULT 'waiting' CHECK (status IN ('waiting', 'caught', 'missed', 'expired')),
  note text,
  answered_at timestamptz,
  expires_at timestamptz NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX drills_waiting_idx ON drills (tenant_id) WHERE status = 'waiting';  -- one at a time
ALTER TABLE drills ENABLE ROW LEVEL SECURITY;
CREATE POLICY service_workspace ON drills TO app_guard USING (service_sees(tenant_id)) WITH CHECK (service_sees(tenant_id));
GRANT SELECT, INSERT, UPDATE ON drills TO app_guard;
