-- LOCAL / TEST ONLY: tenants, per-tenant login roles and controls.
-- In Supabase you create the same login roles (with passwords) and connect n8n/the engine with them.
-- Never give the app the service_role key: it bypasses RLS.
do $$
declare r text;
begin
  foreach r in array array['brand_ai_demo','brand_ai_test_a','brand_ai_test_b','brand_ai_unmapped'] loop
    if not exists (select 1 from pg_roles where rolname = r) then
      execute format('create role %I login inherit in role brand_ai_app', r);
    end if;
  end loop;
end $$;

insert into app.tenants (id, name, env) values
  ('00000000-0000-0000-0000-00000000d001', 'Demo sub-account', 'demo'),
  ('00000000-0000-0000-0000-00000000a001', 'Test tenant A',    'test'),
  ('00000000-0000-0000-0000-00000000b001', 'Test tenant B',    'test')
on conflict do nothing;

insert into app_private.tenant_principals (role_name, tenant_id) values
  ('brand_ai_demo',   '00000000-0000-0000-0000-00000000d001'),
  ('brand_ai_test_a', '00000000-0000-0000-0000-00000000a001'),
  ('brand_ai_test_b', '00000000-0000-0000-0000-00000000b001')
on conflict do nothing;
-- brand_ai_unmapped deliberately has no mapping (must see nothing).

-- Demo: AI drafting on, sending OFF, CRM writes OFF.
insert into app.controls (tenant_id, ai_enabled, send_enabled, crm_write_enabled, emergency_stop, updated_by) values
  ('00000000-0000-0000-0000-00000000d001', true,  false, false, false, 'bootstrap'),
  ('00000000-0000-0000-0000-00000000a001', true,  false, false, false, 'bootstrap'),
  ('00000000-0000-0000-0000-00000000b001', true,  false, false, false, 'bootstrap')
on conflict do nothing;
