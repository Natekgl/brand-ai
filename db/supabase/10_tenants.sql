-- SUPABASE, run by a project admin in the SQL editor AFTER db/migrations/001..004.
-- Creates the demo tenant (Growth Academy) and an empty isolation-probe tenant, each with its OWN restricted
-- login role, plus a login with no tenant (to prove default-deny).
--
-- BEFORE RUNNING: replace the three CHANGE_ME passwords in the editor (generate them in a password manager).
-- Do NOT save the edited file back into the repository. The script refuses to run with the placeholders.
--
-- These logins have no BYPASSRLS, no superuser and no Supabase API role membership. The engine, n8n and the
-- verification script connect ONLY with these roles - never with postgres or the service_role key.
do $$
declare
  pw_demo  text := 'CHANGE_ME_DEMO';
  pw_probe text := 'CHANGE_ME_PROBE';
  pw_unmapped text := 'CHANGE_ME_UNMAPPED';
  demo_id  uuid := '6a0c5d1e-3f4b-4c2a-9e7d-1b2c3d4e5f60';
  probe_id uuid := '7b1d6e2f-4a5c-4d3b-8f8e-2c3d4e5f6071';
begin
  if not (select rolbypassrls or rolsuper from pg_roles where rolname = current_user) then
    raise exception 'run this as the project admin (Supabase "postgres" role): tenant rows are protected by forced RLS';
  end if;
  if pw_demo like 'CHANGE_ME%' or pw_probe like 'CHANGE_ME%' or pw_unmapped like 'CHANGE_ME%' then
    raise exception 'set the three passwords first (in the editor, not in git)';
  end if;

  insert into app.tenants (id, name, env) values
    (demo_id,  'Growth Academy (demo)', 'demo'),
    (probe_id, 'Isolation probe',       'test')
  on conflict (id) do nothing;

  if not exists (select 1 from pg_roles where rolname = 'brand_ai_growth_demo') then
    execute format('create role brand_ai_growth_demo login password %L connection limit 10 in role brand_ai_app', pw_demo);
  else
    execute format('alter role brand_ai_growth_demo password %L', pw_demo);
  end if;
  if not exists (select 1 from pg_roles where rolname = 'brand_ai_isolation_probe') then
    execute format('create role brand_ai_isolation_probe login password %L connection limit 3 in role brand_ai_app', pw_probe);
  else
    execute format('alter role brand_ai_isolation_probe password %L', pw_probe);
  end if;
  if not exists (select 1 from pg_roles where rolname = 'brand_ai_unmapped_probe') then
    execute format('create role brand_ai_unmapped_probe login password %L connection limit 3 in role brand_ai_app', pw_unmapped);
  else
    execute format('alter role brand_ai_unmapped_probe password %L', pw_unmapped);
  end if;

  insert into app_private.tenant_principals (role_name, tenant_id) values
    ('brand_ai_growth_demo',     demo_id),
    ('brand_ai_isolation_probe', probe_id)
  on conflict do nothing;
  -- brand_ai_unmapped_probe deliberately has NO mapping.

  -- Demo: AI drafting on, sending OFF, CRM writes OFF. Probe: everything off.
  insert into app.controls (tenant_id, ai_enabled, send_enabled, crm_write_enabled, emergency_stop,
                            max_daily_drafts, updated_by) values
    (demo_id,  true,  false, false, false, 60, 'supabase-setup'),
    (probe_id, false, false, false, false, 0,  'supabase-setup')
  on conflict (tenant_id) do nothing;
end $$;

-- Sanity check: should return three rows, all false.
select rolname, rolsuper, rolbypassrls, rolcreaterole from pg_roles where rolname like 'brand\_ai\_%' and rolcanlogin;
