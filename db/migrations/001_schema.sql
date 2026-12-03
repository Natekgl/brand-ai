-- Brand AI — Slice 1 schema.
-- Run as a superuser / migration owner only. Application code never uses this role.
create extension if not exists pgcrypto;

create schema if not exists app;
create schema if not exists app_private;

do $$ begin
  if not exists (select 1 from pg_roles where rolname = 'brand_ai_owner') then
    create role brand_ai_owner nologin;            -- owns tables + guarded functions; NOT bypassrls
  end if;
  if not exists (select 1 from pg_roles where rolname = 'brand_ai_app') then
    create role brand_ai_app nologin;              -- privileges group for tenant login roles; NOT bypassrls
  end if;
end $$;

-- ---------------------------------------------------------------- tenants
create table app.tenants (
  id          uuid primary key default gen_random_uuid(),
  name        text not null,
  env         text not null check (env in ('demo','prod','test')),
  created_at  timestamptz not null default now()
);

-- Trusted tenant identity: login role -> tenant. Only the migration owner can write this.
-- session_user cannot be changed by a non-superuser, so a connection cannot impersonate another tenant.
create table app_private.tenant_principals (
  role_name  name primary key,
  tenant_id  uuid not null references app.tenants(id)
);

create or replace function app.current_tenant_id() returns uuid
language sql stable security definer
set search_path = pg_catalog, app_private
as $$ select tenant_id from app_private.tenant_principals where role_name = session_user $$;

-- ---------------------------------------------------------------- controls (read-only to the app)
create table app.controls (
  tenant_id          uuid primary key references app.tenants(id) default app.current_tenant_id(),
  ai_enabled         boolean not null default false,
  send_enabled       boolean not null default false,
  crm_write_enabled  boolean not null default false,
  emergency_stop     boolean not null default false,
  max_daily_drafts   integer not null default 500,
  updated_by         text,
  updated_at         timestamptz not null default now()
);

-- ---------------------------------------------------------------- contacts + memory
create table app.contacts (
  id                     uuid primary key default gen_random_uuid(),
  tenant_id              uuid not null references app.tenants(id) default app.current_tenant_id(),
  ghl_contact_id         text not null,
  email                  text not null,
  first_name             text,
  last_name              text,
  timezone               text not null default 'America/New_York',
  slot_group             char(1) not null check (slot_group in ('A','B')),
  consent_status         text not null default 'unknown' check (consent_status in ('opted_in','unknown','opted_out')),
  dnd                    boolean not null default false,
  suppressed_reason      text check (suppressed_reason in ('unsubscribed','hard_bounce','complaint','manual')),
  holdout                boolean not null default false,
  experiment_arm         text not null default 'agent' check (experiment_arm in ('agent','holdout')),
  lifecycle_stage        text,
  pause_until            timestamptz,
  in_sales_conversation  boolean not null default false,
  last_open_at           timestamptz,
  last_touch_at          timestamptz,
  persona                text,               -- synthetic data only (test label)
  created_at             timestamptz not null default now(),
  unique (tenant_id, ghl_contact_id)
);

create table app.contact_state (
  contact_id        uuid primary key references app.contacts(id) on delete cascade,
  tenant_id         uuid not null references app.tenants(id) default app.current_tenant_id(),
  interests         jsonb not null default '{}'::jsonb,   -- topic -> weight
  owned_offer_ids   text[] not null default '{}',
  opted_into        text[] not null default '{}',         -- lead magnets / forms
  ignored_topics    text[] not null default '{}',
  engagement_score  numeric not null default 0,
  last_reply_at     timestamptz,
  memory            jsonb not null default '{}'::jsonb,   -- review feedback, angles used, etc.
  updated_at        timestamptz not null default now()
);

create table app.events (
  id           bigserial primary key,
  tenant_id    uuid not null references app.tenants(id) default app.current_tenant_id(),
  contact_id   uuid not null references app.contacts(id) on delete cascade,
  type         text not null check (type in ('email_delivered','email_opened','email_clicked','form_submitted',
                    'purchase','refund','page_view','call_booked','reply_inbound','unsubscribed','hard_bounce','complaint')),
  occurred_at  timestamptz not null,
  kb_item_id   text,
  offer_id     text,
  topic        text,
  payload      jsonb not null default '{}'::jsonb,
  dedupe_key   text not null,
  unique (tenant_id, dedupe_key)
);
create index on app.events (contact_id, occurred_at);

-- ---------------------------------------------------------------- verified knowledge
create table app.offers (
  tenant_id          uuid not null references app.tenants(id) default app.current_tenant_id(),
  id                 text not null,
  name               text not null,
  price              numeric(10,2) not null,
  currency           text not null default 'USD',
  who_for            text not null,
  offer_stack        jsonb not null default '[]'::jsonb,
  eligibility_rules  jsonb not null default '{}'::jsonb,
  topics             text[] not null default '{}',
  cta_url            text not null,
  active             boolean not null default true,
  verified           boolean not null default false,
  verified_at        timestamptz,
  primary key (tenant_id, id)
);

create table app.kb_items (
  tenant_id   uuid not null references app.tenants(id) default app.current_tenant_id(),
  id          text not null,
  kind        text not null check (kind in ('course','sop','transcript','testimonial','free_content','lead_magnet','voice')),
  title       text not null,
  url         text,
  body        text not null,
  topics      text[] not null default '{}',
  offer_ids   text[] not null default '{}',
  verified    boolean not null default false,
  source      text,
  updated_at  timestamptz not null default now(),
  tsv         tsvector generated always as (to_tsvector('english', coalesce(title,'') || ' ' || coalesce(body,''))) stored,
  primary key (tenant_id, id)
);
create index on app.kb_items using gin (tsv);

create table app.disclaimers (
  tenant_id   uuid not null references app.tenants(id) default app.current_tenant_id(),
  claim_type  text not null,
  text        text not null,
  primary key (tenant_id, claim_type)
);

-- ---------------------------------------------------------------- decisions, drafts, sends
create table app.runs (
  id           uuid primary key default gen_random_uuid(),
  tenant_id    uuid not null references app.tenants(id) default app.current_tenant_id(),
  workflow     text not null,
  as_of        timestamptz not null,
  started_at   timestamptz not null default now(),
  finished_at  timestamptz,
  counts       jsonb not null default '{}'::jsonb,
  errors       jsonb not null default '[]'::jsonb
);

create table app.ai_decisions (
  id          uuid primary key default gen_random_uuid(),
  tenant_id   uuid not null references app.tenants(id) default app.current_tenant_id(),
  run_id      uuid references app.runs(id),
  contact_id  uuid not null references app.contacts(id) on delete cascade,
  slot_date   date not null,
  step        text not null check (step in ('planner','writer','qa')),
  model       text not null,
  input_hash  text not null,
  candidates  jsonb,
  output      jsonb,
  usage       jsonb,
  cost_usd    numeric(12,6) not null default 0,
  created_at  timestamptz not null default now()
);

create table app.drafts (
  id                uuid primary key default gen_random_uuid(),
  tenant_id         uuid not null references app.tenants(id) default app.current_tenant_id(),
  contact_id        uuid not null references app.contacts(id) on delete cascade,
  run_id            uuid references app.runs(id),
  slot_date         date not null,
  email_type        text not null check (email_type in ('value','pitch')),
  angle             text,
  subject           text not null,
  preheader         text,
  body_text         text not null,
  claims            jsonb not null default '[]'::jsonb,
  used_kb_item_ids  text[] not null default '{}',
  used_offer_id     text,
  qa_status         text not null check (qa_status in ('passed','failed')),
  qa_result         jsonb not null default '{}'::jsonb,
  -- v1: no automatic approval. There is deliberately no 'auto' state.
  approval_state    text not null default 'pending' check (approval_state in ('pending','approved','rejected')),
  reviewer          text,
  reviewed_at       timestamptz,
  review_note       text,
  edited            boolean not null default false,
  created_at        timestamptz not null default now(),
  check (approval_state = 'pending' or (reviewer is not null and length(trim(reviewer)) > 0 and reviewed_at is not null))
);
-- one live draft per contact per slot day (a rejected draft can be regenerated)
create unique index drafts_one_live_per_slot on app.drafts (tenant_id, contact_id, slot_date)
  where approval_state in ('pending','approved');

create table app.sends (
  id                   uuid primary key default gen_random_uuid(),
  tenant_id            uuid not null references app.tenants(id) default app.current_tenant_id(),
  draft_id             uuid not null references app.drafts(id),
  contact_id           uuid not null references app.contacts(id),
  idempotency_key      text not null,
  tracking_token       text not null unique,
  status               text not null check (status in ('sending','sent','unknown','retryable','failed')),
  attempts             integer not null default 1,
  provider             text,
  provider_message_id  text,
  last_error           text,
  reserved_at          timestamptz not null default now(),
  updated_at           timestamptz not null default now(),
  sent_at              timestamptz,
  unique (tenant_id, idempotency_key)
);

-- Exposures = content a contact has ACTUALLY received. Written only by the send-result functions.
create table app.exposures (
  id          bigserial primary key,
  tenant_id   uuid not null references app.tenants(id) default app.current_tenant_id(),
  contact_id  uuid not null references app.contacts(id) on delete cascade,
  send_id     uuid not null references app.sends(id),
  kb_item_id  text,
  offer_id    text,
  exposed_at  timestamptz not null
);

create table app.audit_log (
  id         bigserial primary key,
  tenant_id  uuid not null references app.tenants(id) default app.current_tenant_id(),
  actor      text not null check (actor in ('system','ai','user')),
  action     text not null,
  entity     text not null,
  entity_id  text,
  detail     jsonb not null default '{}'::jsonb,
  at         timestamptz not null default now()
);
