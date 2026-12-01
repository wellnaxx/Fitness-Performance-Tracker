TRUNCATE users RESTART IDENTITY CASCADE;
INSERT INTO users (id, username, email, first_name, last_name, date_of_birth, password_hash)
OVERRIDING SYSTEM VALUE VALUES
    (7, 'owner', 'owner@example.com', 'Test', 'Owner', '2000-01-01', 'hash'),
    (8, 'other', 'other@example.com', 'Test', 'Other', '2000-01-01', 'hash');
SELECT setval(pg_get_serial_sequence('users', 'id'), 100);
INSERT INTO exercises (id, name, muscle_group, is_compound, is_custom, created_by)
OVERRIDING SYSTEM VALUE VALUES
    (13, 'Global', 'legs', TRUE, FALSE, NULL),
    (19, 'Custom', 'legs', TRUE, TRUE, 7);
SELECT setval(pg_get_serial_sequence('exercises', 'id'), 100);
INSERT INTO workouts (id, user_id, name, workout_date)
OVERRIDING SYSTEM VALUE VALUES
    (11, 7, 'Workout', '2026-01-01'), (12, 8, 'Other', '2026-01-01');
SELECT setval(pg_get_serial_sequence('workouts', 'id'), 100);
