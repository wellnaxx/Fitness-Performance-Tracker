UPDATE user_goals
SET is_active = TRUE
WHERE id = %s AND user_id = %s;
