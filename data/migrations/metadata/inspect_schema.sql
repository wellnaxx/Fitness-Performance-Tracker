SELECT to_regclass('public.schema_migrations') IS NOT NULL AS has_history,
       EXISTS (
           SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
           WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p')
             AND c.relname <> 'schema_migrations'
       ) AS has_tables;
