-- Live checking: a per-user milli-credit meter (1 credit = 1000 milli), topped up one credit at a time
-- through the ledger (a hold plus a 'live_topup' settle), and per-user daily usage. No text is stored.
ALTER TABLE users ADD COLUMN live_milli INTEGER NOT NULL DEFAULT 0;

CREATE TABLE live_usage (
  user_id TEXT NOT NULL,
  day TEXT NOT NULL,
  requests INTEGER NOT NULL DEFAULT 0,
  input_tokens INTEGER NOT NULL DEFAULT 0,
  output_tokens INTEGER NOT NULL DEFAULT 0,
  raw_cost_micro INTEGER NOT NULL DEFAULT 0,
  milli_charged INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (user_id, day)
);
