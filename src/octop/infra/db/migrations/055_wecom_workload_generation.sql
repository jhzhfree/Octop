ALTER TABLE wecom_directory_members ADD COLUMN active_generation BIGINT NOT NULL DEFAULT 0;
UPDATE wecom_directory_members SET active_generation = active_since;
UPDATE _schema_version SET version = 55;
