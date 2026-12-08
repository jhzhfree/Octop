CREATE TABLE procurement_requests (
    request_id TEXT PRIMARY KEY,
    owner_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    cost_center TEXT NOT NULL,
    destination TEXT NOT NULL,
    arguments_json TEXT NOT NULL,
    state TEXT NOT NULL,
    approval_id TEXT,
    receipt_json TEXT,
    created_at BIGINT NOT NULL
);
CREATE INDEX idx_procurement_owner ON procurement_requests(owner_id, created_at);
UPDATE _schema_version SET version = 52;
