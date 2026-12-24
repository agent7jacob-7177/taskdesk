-- Demo data set, part 6: the money ledger (fin_entry_add). Vendors and prices are made up.
DO $$
DECLARE
  v record;
  d date := (now() AT TIME ZONE 'America/New_York')::date;
  v_id bigint;
BEGIN
  FOR v IN SELECT * FROM (VALUES
      ('cost',    'subscription', 'Example AI',        'Coding assistant plan, 5x', 100.00, 'month', 120, NULL::int, NULL),
      ('cost',    'subscription', 'Example Cloud',     'Off-site backup space',       6.00, 'month', 200, NULL,      'demo-ops'),
      ('cost',    'domain',       'Example Registrar', 'orchard.example domain',     14.00, 'year',  300, NULL,      'orchard-app'),
      ('cost',    'account',      'Example Store',     'Developer account',          99.00, 'year',   90, NULL,      'orchard-app'),
      ('cost',    'electricity',  'Example Power',     'Estimate for the home lab',  23.00, 'month', 150, NULL,      NULL),
      ('cost',    'hardware',     'Example Hardware',  'Weather station kit',       180.00, 'once',   45, 12,        'weather'),
      ('revenue', 'other',        'Example Store',     'Orchard app sales',          42.00, 'month',  60, NULL,      'orchard-app')
    ) AS t(kind, category, vendor, item, amount, cadence, age, spread, project)
  LOOP
    v_id := fin_entry_add('owner', jsonb_strip_nulls(jsonb_build_object(
      'kind', v.kind, 'category', v.category, 'vendor', v.vendor, 'item', v.item, 'amount_usd', v.amount,
      'cadence', v.cadence, 'starts_on', d - v.age, 'spread_months', v.spread, 'project', v.project,
      'confidence', CASE WHEN v.category = 'electricity' THEN 'assumed' ELSE 'confirmed' END,
      'source', CASE WHEN v.category = 'electricity' THEN 'estimate from the power meter' ELSE 'demo invoice' END)));
    UPDATE fin_ledger SET created_at = now() - make_interval(days => v.age),
           updated_at = now() - make_interval(days => v.age) WHERE id = v_id;
    UPDATE fin_ledger_events SET at = now() - make_interval(days => v.age) WHERE entry_id = v_id;
  END LOOP;
END $$;
