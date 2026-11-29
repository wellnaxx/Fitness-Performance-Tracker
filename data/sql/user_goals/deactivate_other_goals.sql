UPDATE user_goals
SET is_active = FALSE
WHERE user_id = %s AND id <> %s AND is_active = TRUE;
