INSERT INTO workout_exercises (id, workout_id, exercise_id, order_index)
OVERRIDING SYSTEM VALUE VALUES (17, 11, 13, 0), (18, 11, 19, 1), (19, 11, 13, 2);
SELECT setval(pg_get_serial_sequence('workout_exercises', 'id'), 100);
INSERT INTO set_entries (id, workout_exercise_id, set_number, reps, weight)
OVERRIDING SYSTEM VALUE VALUES (31, 17, 1, 5, 20), (32, 17, 2, 5, 20), (33, 17, 3, 5, 20);
SELECT setval(pg_get_serial_sequence('set_entries', 'id'), 100);
