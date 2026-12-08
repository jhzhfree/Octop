CREATE TABLE wecom_directory_settings (
  provider_id INTEGER PRIMARY KEY REFERENCES sso_providers(id) ON DELETE CASCADE,
  corp_id TEXT NOT NULL,
  secret_enc BLOB NOT NULL
);
CREATE TABLE wecom_directory_departments (
  provider_id INTEGER NOT NULL REFERENCES wecom_directory_snapshots(provider_id) ON DELETE CASCADE,
  department_id BIGINT NOT NULL,
  parent_id BIGINT NOT NULL,
  name TEXT NOT NULL,
  PRIMARY KEY (provider_id, department_id)
);
ALTER TABLE wecom_directory_members ADD COLUMN display_name TEXT NOT NULL DEFAULT '';
ALTER TABLE wecom_directory_members ADD COLUMN department_ids_json TEXT NOT NULL DEFAULT '[]';
UPDATE _schema_version SET version = 53;
