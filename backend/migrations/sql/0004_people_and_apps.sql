-- Two people may connect the same app under the same name; each sees only their own.
ALTER TABLE connector_installs DROP CONSTRAINT connector_installs_tenant_id_label_key;
CREATE UNIQUE INDEX connector_installs_label_idx ON connector_installs (tenant_id, owner_member_id, label) NULLS NOT DISTINCT;

-- Accounts of people who had left before their keys were deleted with them.
WITH gone AS (
  DELETE FROM connector_installs i USING members m WHERE m.id = i.owner_member_id AND m.status = 'removed' RETURNING i.id)
DELETE FROM vault_secrets WHERE owner_kind = 'connector' AND owner_id IN (SELECT id FROM gone);
