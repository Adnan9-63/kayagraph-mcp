-- KayaGraph MCP PostgreSQL 16 Schema (Milestone 1)

CREATE TABLE IF NOT EXISTS parsed_documents (
    sha256 VARCHAR(64) PRIMARY KEY,
    doc_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    page_count INTEGER NOT NULL,
    target_pages JSONB NOT NULL DEFAULT '[]'::jsonb,
    payload JSONB NOT NULL,
    parser_version TEXT NOT NULL DEFAULT '1.0.0',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_parsed_documents_doc_id
    ON parsed_documents (doc_id);

CREATE TABLE IF NOT EXISTS project_graph_runs (
    run_id UUID PRIMARY KEY,
    tool_name TEXT NOT NULL,
    project_id TEXT,
    status TEXT NOT NULL,
    calibrated_confidence DOUBLE PRECISION NOT NULL,
    envelope JSONB NOT NULL,
    audit_hash VARCHAR(64) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_project_graph_runs_tool
    ON project_graph_runs (tool_name, created_at DESC);

CREATE TABLE IF NOT EXISTS action_outbox (
    outbox_id UUID PRIMARY KEY,
    idempotency_key UUID NOT NULL UNIQUE,
    run_id UUID REFERENCES project_graph_runs(run_id) ON DELETE SET NULL,
    action_type TEXT NOT NULL,
    target_system TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    attempts INTEGER NOT NULL DEFAULT 0,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_action_outbox_status
    ON action_outbox (status, created_at);

CREATE TABLE IF NOT EXISTS audit_ledger (
    seq BIGSERIAL PRIMARY KEY,
    entry_id UUID NOT NULL UNIQUE,
    run_id UUID REFERENCES project_graph_runs(run_id) ON DELETE SET NULL,
    tool_name TEXT NOT NULL,
    event_type TEXT NOT NULL,
    payload JSONB NOT NULL,
    prev_hash VARCHAR(64) NOT NULL,
    entry_hash VARCHAR(64) NOT NULL UNIQUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_audit_ledger_run_id
    ON audit_ledger (run_id, seq);
