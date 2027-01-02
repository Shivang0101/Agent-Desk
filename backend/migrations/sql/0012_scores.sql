-- How often a real AI answered a fixed set of questions rightly (app/score.py). It is about a made-up company and belongs to
-- no workspace. Anyone may read it; only the command `score`, which runs with the owner's rights, writes it.
CREATE TABLE scores (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  at timestamptz NOT NULL DEFAULT now(),
  version text NOT NULL,
  result jsonb NOT NULL
);
GRANT SELECT ON scores TO app_api;
