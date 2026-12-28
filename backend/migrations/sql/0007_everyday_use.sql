-- A payee can be removed. The row stays, because old payments point at it; its name is free again.
ALTER TABLE payees ADD COLUMN removed_at timestamptz;
DROP INDEX payees_name_idx;
CREATE UNIQUE INDEX payees_name_idx ON payees (tenant_id, lower(name)) WHERE removed_at IS NULL;

-- Kept here and not only in the program: a version from before this column would still see the payee.
CREATE FUNCTION no_removed_payee() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF EXISTS (SELECT 1 FROM payees WHERE id = NEW.payee_id AND removed_at IS NOT NULL) THEN
    RAISE EXCEPTION 'this payee was removed';
  END IF;
  RETURN NEW;
END $$;
CREATE TRIGGER no_removed_payee BEFORE INSERT ON payouts FOR EACH ROW EXECUTE FUNCTION no_removed_payee();

-- ------------------------------------------------------------ how "Rob my agent" went so far
-- Games are deleted after two days; only these numbers stay. No text, no address, nothing about who played.
CREATE TABLE practice_score (outcome text PRIMARY KEY, games int NOT NULL DEFAULT 0);
ALTER TABLE practice_score ENABLE ROW LEVEL SECURITY; -- reached only through the functions below
ALTER TABLE practice_line ADD COLUMN counted boolean NOT NULL DEFAULT false;

CREATE FUNCTION count_game(game uuid, how text) RETURNS void
LANGUAGE sql SECURITY DEFINER SET search_path = public, pg_temp AS $$
  WITH once AS (UPDATE practice_line SET counted = true WHERE session_id = game AND NOT counted RETURNING 1)
  INSERT INTO practice_score (outcome, games) SELECT how, 1 FROM once
  ON CONFLICT (outcome) DO UPDATE SET games = practice_score.games + 1
$$;
CREATE FUNCTION game_score() RETURNS TABLE (outcome text, games int)
LANGUAGE sql STABLE SECURITY DEFINER SET search_path = public, pg_temp AS $$
  SELECT s.outcome, s.games FROM practice_score s
$$;
REVOKE ALL ON FUNCTION count_game(uuid, text), game_score() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION count_game(uuid, text), game_score() TO app_api;

-- Someone who joins brings their browser's time zone. Schedules that were made for them before that follow.
GRANT UPDATE (timezone, next_run_at) ON schedules TO app_guard;
