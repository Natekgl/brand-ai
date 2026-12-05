-- Tenant-scoped foreign keys.
-- Postgres checks foreign keys without row-level security, so a single-column FK such as
-- events.contact_id -> contacts.id let one tenant insert rows pointing at another tenant's contact (and use the
-- FK error as an existence oracle). Every cross-table reference now includes tenant_id, so a reference can only
-- point at a row of the same tenant.
alter table app.contacts add constraint contacts_tenant_id_id_key unique (tenant_id, id);
alter table app.runs     add constraint runs_tenant_id_id_key     unique (tenant_id, id);
alter table app.drafts   add constraint drafts_tenant_id_id_key   unique (tenant_id, id);
alter table app.sends    add constraint sends_tenant_id_id_key    unique (tenant_id, id);

do $$
declare
  r record;
  refs constant text[][] := array[
    -- table,          column,       parent,     on delete
    ['contact_state', 'contact_id', 'contacts', 'cascade'],
    ['events',        'contact_id', 'contacts', 'cascade'],
    ['ai_decisions',  'contact_id', 'contacts', 'cascade'],
    ['ai_decisions',  'run_id',     'runs',     'no action'],
    ['drafts',        'contact_id', 'contacts', 'cascade'],
    ['drafts',        'run_id',     'runs',     'no action'],
    ['sends',         'draft_id',   'drafts',   'no action'],
    ['sends',         'contact_id', 'contacts', 'no action'],
    ['exposures',     'contact_id', 'contacts', 'cascade'],
    ['exposures',     'send_id',    'sends',    'no action']];
  i int;
begin
  for i in 1 .. array_length(refs, 1) loop
    for r in
      select c.conname from pg_constraint c
       where c.conrelid = format('app.%I', refs[i][1])::regclass and c.contype = 'f'
         and c.confrelid = format('app.%I', refs[i][3])::regclass
         and c.conkey = array[(select attnum from pg_attribute
                                where attrelid = c.conrelid and attname = refs[i][2])]
    loop
      execute format('alter table app.%I drop constraint %I', refs[i][1], r.conname);
    end loop;
    execute format('alter table app.%I add constraint %I foreign key (tenant_id, %I) references app.%I (tenant_id, id) on delete %s',
                   refs[i][1], refs[i][1] || '_' || refs[i][2] || '_tenant_fkey', refs[i][2], refs[i][3], refs[i][4]);
  end loop;
end $$;
