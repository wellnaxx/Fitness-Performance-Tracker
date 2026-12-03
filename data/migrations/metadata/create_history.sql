CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version BIGINT PRIMARY KEY CHECK (version >= 0),
    filename TEXT NOT NULL UNIQUE,
    checksum CHAR(64) NOT NULL CHECK (checksum ~ '^[0-9a-f]{64}$'),
    applied_at TIMESTAMPTZ NOT NULL DEFAULT clock_timestamp(),
    baselined BOOLEAN NOT NULL DEFAULT FALSE
);
