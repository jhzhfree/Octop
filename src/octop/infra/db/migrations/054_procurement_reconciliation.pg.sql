ALTER TABLE procurement_requests ADD COLUMN reconciliation TEXT CHECK (reconciliation IN ('APPLIED', 'NOT_APPLIED'));
UPDATE _schema_version SET version = 54;
