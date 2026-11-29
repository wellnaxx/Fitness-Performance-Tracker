-- Apply once to an existing database, in one transaction:
-- psql -v ON_ERROR_STOP=1 --single-transaction -f data/migrations/001_enforce_invariants.sql
-- Existing conflicts abort the upgrade; this script never deletes or renumbers data.
CREATE EXTENSION IF NOT EXISTS btree_gist;

-- users_username_key and users_email_key already exist on the original schema.
CREATE UNIQUE INDEX user_goals_one_active_per_user
    ON public.user_goals (user_id) WHERE is_active = TRUE;

ALTER TABLE public.exercises ADD CONSTRAINT exercises_visible_name_excl
    EXCLUDE USING gist (
        name WITH =,
        (int8range(created_by::bigint, created_by::bigint, '[]')) WITH &&
    );

ALTER TABLE public.workout_exercises
    ADD CONSTRAINT workout_exercises_workout_id_order_index_key
    UNIQUE (workout_id, order_index) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE public.set_entries
    ADD CONSTRAINT set_entries_workout_exercise_id_set_number_key
    UNIQUE (workout_exercise_id, set_number) DEFERRABLE INITIALLY DEFERRED;

ALTER TABLE public.workout_template_exercises
    ADD CONSTRAINT workout_template_exercises_template_order_key
    UNIQUE (workout_template_id, order_index) DEFERRABLE INITIALLY DEFERRED;
