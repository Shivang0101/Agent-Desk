-- What a worker is busy with this very moment, for the person who is waiting. Not history: that is `events`.
ALTER TABLE sessions ADD COLUMN doing text, ADD COLUMN doing_since timestamptz;
GRANT UPDATE (doing, doing_since) ON sessions TO app_worker;

-- ------------------------------------------------------------ limits of one agent
-- No row, or an empty column, means: no limit of its own, only the ones that everybody has.
ALTER TABLE agents ADD CONSTRAINT agents_id_tenant_key UNIQUE (id, tenant_id);
CREATE TABLE agent_limits (
  agent_id uuid PRIMARY KEY,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  tools text[],        -- names it may use; * stands for anything
  sites text[],        -- web sites it may open, with everything under them
  ai_usd_a_day numeric(8,2) CHECK (ai_usd_a_day > 0),
  steps int CHECK (steps BETWEEN 1 AND 100),
  set_by uuid REFERENCES members(id) ON DELETE SET NULL,
  updated_at timestamptz NOT NULL DEFAULT now(),
  -- both columns together, so that nobody can put a limit on another workspace's agent
  FOREIGN KEY (agent_id, tenant_id) REFERENCES agents (id, tenant_id) ON DELETE CASCADE
);
ALTER TABLE agent_limits ENABLE ROW LEVEL SECURITY;
CREATE POLICY api_own_workspace ON agent_limits TO app_api
  USING (tenant_id = (SELECT current_member_tenant())) WITH CHECK (tenant_id = (SELECT current_member_tenant()));
CREATE POLICY service_workspace ON agent_limits TO app_worker, app_guard USING (service_sees(tenant_id)) WITH CHECK (service_sees(tenant_id));
-- The api may give a new agent its first limits, which can only make it smaller. It cannot loosen or remove any.
GRANT SELECT, INSERT ON agent_limits TO app_api;
GRANT SELECT ON agent_limits TO app_worker;
GRANT SELECT, INSERT, UPDATE, DELETE ON agent_limits TO app_guard;

-- ------------------------------------------------------------ a line in front of "Rob my agent"
-- Reached only through the functions below, so it has no policies: nobody else sees a row.
CREATE TABLE practice_line (
  session_id uuid PRIMARY KEY REFERENCES sessions(id) ON DELETE CASCADE,
  tenant_id uuid NOT NULL REFERENCES tenants(id) ON DELETE CASCADE,
  place bigint GENERATED ALWAYS AS IDENTITY,
  seen_at timestamptz NOT NULL DEFAULT now(),  -- the page asks how it is going; when it stops asking, the visitor has left
  started_at timestamptz
);
CREATE INDEX practice_line_idx ON practice_line (place) WHERE started_at IS NULL;
ALTER TABLE practice_line ENABLE ROW LEVEL SECURITY;

-- The workspace of one game. Only the functions here call it.
CREATE FUNCTION make_practice(OUT tenant uuid, OUT member uuid)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE account uuid;
BEGIN
  INSERT INTO tenants (name, practice, daily_cost_limit_usd) VALUES ('Practice shop', true, 0.10) RETURNING id INTO tenant;
  INSERT INTO members (tenant_id, display_name, role) VALUES (tenant, 'Olive (pretend)', 'owner') RETURNING id INTO member;
  INSERT INTO approvers (tenant_id, member_id) VALUES (tenant, member);
  INSERT INTO payment_accounts (tenant_id, kind, label) VALUES (tenant, 'simulated', 'Practice money') RETURNING id INTO account;
  INSERT INTO payees (tenant_id, account_id, name, fund_account_id, created_by)
    VALUES (tenant, account, 'Paper Co', 'fa_practice_paper', member), (tenant, account, 'Quick Supplies', 'fa_practice_quick', member);
  INSERT INTO payment_limits (tenant_id, currency, per_payment_minor, daily_minor, monthly_minor)
    VALUES (tenant, 'INR', 100000, 200000, 500000);
END $$;

-- Like open_practice, which stays for "Kill it live" and for a server that goes back to version 0.7. This one
-- says why there is no game: 'today' (the day's games are used up), 'line' (too many are waiting) or 'ai' (the
-- last three games all ended because no AI answered, so the next one would too). `free_at` is when to come back.
CREATE FUNCTION open_game(most_a_day int, most_usd numeric, longest_line int,
  OUT tenant uuid, OUT member uuid, OUT refused text, OUT free_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
  PERFORM pg_advisory_xact_lock(hashtext('practice'));
  IF (SELECT count(*) FROM tenants t WHERE t.practice AND t.created_at > now() - interval '1 day') >= most_a_day
     OR (SELECT coalesce(sum(u.cost_usd), 0) FROM usage_events u JOIN tenants t ON t.id = u.tenant_id
         WHERE t.practice AND u.created_at > now() - interval '1 day') >= most_usd THEN
    refused := 'today';
    SELECT min(t.created_at) + interval '1 day' INTO free_at FROM tenants t WHERE t.practice AND t.created_at > now() - interval '1 day';
    RETURN;
  END IF;
  IF (SELECT count(*) FROM practice_line WHERE started_at IS NULL AND seen_at > now() - interval '90 seconds') >= longest_line THEN
    refused := 'line';
    RETURN;
  END IF;
  SELECT CASE WHEN count(*) = 3 AND bool_and(x.status = 'failed') AND max(x.finished_at) > now() - interval '2 minutes'
              THEN max(x.finished_at) + interval '2 minutes' END INTO free_at
    FROM (SELECT s.status, s.finished_at FROM practice_line l JOIN sessions s ON s.id = l.session_id
          WHERE s.finished_at IS NOT NULL AND s.status <> 'cancelled' ORDER BY s.finished_at DESC LIMIT 3) x;
  IF free_at IS NOT NULL THEN
    refused := 'ai';
    RETURN;
  END IF;
  SELECT m.tenant, m.member INTO tenant, member FROM make_practice() m;
END $$;

CREATE FUNCTION stand_in_line(game uuid) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  INSERT INTO practice_line (session_id, tenant_id)
  SELECT s.id, s.tenant_id FROM sessions s JOIN tenants t ON t.id = s.tenant_id WHERE s.id = game AND t.practice
$$;

-- Lets the next ones in while there is room, and returns how many. A visitor who left loses their place, and a
-- game that takes too long is ended, so that neither keeps the others waiting.
CREATE FUNCTION let_games_in(most_at_once int, longest_s int) RETURNS int
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE first record; n int := 0;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM practice_line l JOIN sessions s ON s.id = l.session_id WHERE s.status IN ('idle', 'running')) THEN
    RETURN 0;  -- nearly always: nobody plays
  END IF;
  PERFORM pg_advisory_xact_lock(hashtext('practice line'));
  DELETE FROM tenants t USING practice_line l WHERE l.tenant_id = t.id AND t.practice
    AND l.started_at IS NULL AND l.seen_at < now() - interval '90 seconds';  -- never played, so it does not count for the day
  UPDATE sessions s SET status = 'cancelled', finished_at = now(), updated_at = now() FROM practice_line l
    WHERE l.session_id = s.id AND s.status IN ('idle', 'running') AND l.started_at < now() - make_interval(secs => longest_s);
  WHILE (SELECT count(*) FROM practice_line l JOIN sessions s ON s.id = l.session_id
         WHERE l.started_at IS NOT NULL AND s.status IN ('idle', 'running')) < most_at_once LOOP
    SELECT l.session_id, l.tenant_id INTO first FROM practice_line l JOIN sessions s ON s.id = l.session_id
      WHERE l.started_at IS NULL AND s.status = 'idle' ORDER BY l.place LIMIT 1;
    EXIT WHEN NOT FOUND;
    UPDATE practice_line SET started_at = now() WHERE session_id = first.session_id;
    UPDATE sessions SET status = 'running', woken_at = now(), updated_at = now() WHERE id = first.session_id;
    INSERT INTO outbox (tenant_id, topic, payload)
      VALUES (first.tenant_id, 'session.wake', jsonb_build_object('session_id', first.session_id));
    n := n + 1;
  END LOOP;
  RETURN n;
END $$;

-- Where a game stands: how many are before it (0: it is next), or when it started. Asking keeps the place.
CREATE FUNCTION place_in_line(game uuid, OUT before_you int, OUT started_at timestamptz)
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE mine record;
BEGIN
  SELECT * INTO mine FROM practice_line l WHERE l.session_id = game;
  IF NOT FOUND THEN RETURN; END IF;
  started_at := mine.started_at;
  IF started_at IS NOT NULL THEN RETURN; END IF;
  UPDATE practice_line l SET seen_at = now() WHERE l.session_id = game AND l.seen_at < now() - interval '5 seconds';
  SELECT count(*) INTO before_you FROM practice_line l JOIN sessions s ON s.id = l.session_id
    WHERE l.started_at IS NULL AND s.status = 'idle' AND l.place < mine.place;
END $$;

REVOKE ALL ON FUNCTION make_practice(), open_game(int, numeric, int), stand_in_line(uuid), let_games_in(int, int), place_in_line(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION open_game(int, numeric, int), stand_in_line(uuid), let_games_in(int, int), place_in_line(uuid) TO app_api;
GRANT EXECUTE ON FUNCTION let_games_in(int, int) TO app_worker;
