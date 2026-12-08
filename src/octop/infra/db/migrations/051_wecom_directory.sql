CREATE TABLE wecom_directory_snapshots (
  provider_id INTEGER PRIMARY KEY REFERENCES sso_providers(id) ON DELETE CASCADE,
  corp_id TEXT NOT NULL,
  started_at BIGINT NOT NULL,
  completed_at BIGINT NOT NULL
);
CREATE TABLE wecom_directory_members (
  provider_id INTEGER NOT NULL REFERENCES wecom_directory_snapshots(provider_id) ON DELETE CASCADE,
  subject TEXT NOT NULL,
  enabled INTEGER NOT NULL CHECK (enabled IN (0, 1)),
  active_since BIGINT NOT NULL,
  PRIMARY KEY (provider_id, subject)
);
UPDATE _schema_version SET version = 51;
