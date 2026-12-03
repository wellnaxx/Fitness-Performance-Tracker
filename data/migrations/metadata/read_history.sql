SELECT version, filename, checksum, applied_at, baselined
FROM public.schema_migrations
ORDER BY version;
