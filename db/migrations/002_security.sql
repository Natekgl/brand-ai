-- Ownership, row-level security and grants.
-- Tenant identity comes ONLY from app.current_tenant_id() (login role -> tenant mapping).
-- No policy reads a session setting, so set_config()/SET cannot change which tenant a connection sees.

-- A non-superuser admin (e.g. Supabase's "postgres") can only hand ownership to a role that may create objects
-- in the schema. brand_ai_owner cannot log in, so this grants nothing to the application.
grant usage, create on schema app to brand_ai_owner;

do $$
declare t text;
begin
  foreach t in array array['tenants','controls','contacts','contact_state','events','offers','kb_items',
                           'disclaimers','runs','ai_decisions','drafts','sends','exposures','audit_log']
  loop
    execute format('alter table app.%I owner to brand_ai_owner', t);
    execute format('alter table app.%I enable row level security', t);
    execute format('alter table app.%I force row level security', t);   -- applies to the owner too
  end loop;
  foreach t in array array['controls','contacts','contact_state','events','offers','kb_items',
                           'disclaimers','runs','ai_decisions','drafts','sends','exposures','audit_log']
  loop
    execute format('drop policy if exists tenant_isolation on app.%I', t);
    execute format('create policy tenant_isolation on app.%I using (tenant_id = app.current_tenant_id()) '
                   'with check (tenant_id = app.current_tenant_id())', t);
  end loop;
end $$;

drop policy if exists tenant_self on app.tenants;
create policy tenant_self on app.tenants using (id = app.current_tenant_id());

alter sequence app.events_id_seq owner to brand_ai_owner;
alter sequence app.exposures_id_seq owner to brand_ai_owner;
alter sequence app.audit_log_id_seq owner to brand_ai_owner;

-- ---------------------------------------------------------------- grants
revoke all on schema app_private from public;
revoke all on all tables in schema app_private from public;
revoke all on all tables in schema app from public;
grant usage on schema app to brand_ai_app, brand_ai_owner;
grant usage on schema app_private to brand_ai_owner;
grant select on app_private.tenant_principals to brand_ai_owner;
alter function app.current_tenant_id() owner to brand_ai_owner;  -- least privilege: can only read the mapping
revoke all on function app.current_tenant_id() from public;
grant execute on function app.current_tenant_id() to brand_ai_app, brand_ai_owner;

grant select on app.tenants, app.controls to brand_ai_app;                         -- controls: READ ONLY
grant select, insert, update on app.contacts, app.contact_state, app.offers, app.kb_items,
                                app.disclaimers, app.runs to brand_ai_app;
grant select, insert on app.events, app.ai_decisions, app.audit_log to brand_ai_app;
grant usage on sequence app.events_id_seq, app.audit_log_id_seq to brand_ai_app;

-- drafts: the engine can create and read drafts but can NEVER set approval fields.
grant select on app.drafts to brand_ai_app;
grant insert (tenant_id, contact_id, run_id, slot_date, email_type, angle, subject, preheader, body_text, claims,
              used_kb_item_ids, used_offer_id, qa_status, qa_result) on app.drafts to brand_ai_app;

-- sends / exposures: read-only to the app; written only through the guarded functions in 003.
grant select on app.sends, app.exposures to brand_ai_app;

-- the owner role (used by guarded functions) needs full DML within RLS
grant select, insert, update on all tables in schema app to brand_ai_owner;
grant usage on all sequences in schema app to brand_ai_owner;
