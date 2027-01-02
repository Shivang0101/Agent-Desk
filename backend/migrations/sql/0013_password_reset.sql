-- A link with which somebody who lost their password chooses a new one. It is an invitation that names the sign-in it belongs
-- to, so it can never make another person the member, and it works only while that member still signs in with that name.
ALTER TABLE invites ADD COLUMN resets text;
