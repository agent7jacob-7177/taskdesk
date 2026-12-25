-- 051 wall_show (task 2553): what a screen on /wall shows: the views in turn, or one of them until it is changed.
-- One row in entity_settings, key 'wall_show'; no row means turns. The app has no write right on any table, so it
-- writes through this function, which can write this one key only.
CREATE OR REPLACE FUNCTION wall_show_set(p_actor text, p_show text) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path FROM CURRENT
    AS $$
BEGIN
  IF p_show IS NULL OR p_show NOT IN ('turns', 'clock', 'live') THEN
    RAISE EXCEPTION 'wall_show is turns, clock or live' USING ERRCODE = 'check_violation';
  END IF;
  IF coalesce(btrim(p_actor), '') = '' THEN
    RAISE EXCEPTION 'an actor is required' USING ERRCODE = 'check_violation';
  END IF;
  INSERT INTO entity_settings AS s (key, value, note)
  VALUES ('wall_show', p_show, 'what /wall shows (task 2553); set by ' || p_actor)
  ON CONFLICT (key) DO UPDATE SET value = excluded.value, note = excluded.note;
  RETURN p_show;
END $$;

COMMENT ON FUNCTION wall_show_set(text, text) IS
  'Set what the wall screens on /wall show: turns, clock or live (task 2553).';

REVOKE ALL ON FUNCTION wall_show_set(text, text) FROM PUBLIC;
DO $$
DECLARE
  r text;
BEGIN
  FOREACH r IN ARRAY ARRAY['taskdesk_app', 'agents'] LOOP
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('GRANT EXECUTE ON FUNCTION wall_show_set(text, text) TO %I', r);
    ELSE
      RAISE NOTICE 'role % does not exist; grant skipped', r;
    END IF;
  END LOOP;
END $$;
