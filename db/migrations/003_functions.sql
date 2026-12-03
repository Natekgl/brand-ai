-- Cadence, human review and duplicate-safe send state machine.
-- Guarded functions are SECURITY DEFINER owned by brand_ai_owner (no BYPASSRLS, FORCE RLS on all tables),
-- so they still only see the caller's tenant: app.current_tenant_id() resolves from session_user.

-- ---------------------------------------------------------------- cadence / eligibility
-- States: suppressed (permanent 0) | holdout (0 AI email) | paused (0 until pause ends)
--         reduced (1 per 7 days) | active (3 per rolling 7 days, >= 2 days apart, i.e. >= 40h)
-- Slot days in the contact's local timezone: A = Mon/Wed/Fri, B = Tue/Thu/Sat.
-- "Touches" = live drafts (pending/approved), so dry-run drafting obeys the cadence before anything is sent.
create or replace function app.contact_cadence(p_as_of timestamptz)
returns table (contact_id uuid, local_date date, cadence_state text, eligible boolean, reason text)
language sql stable security invoker
set search_path = pg_catalog, app
as $$
with base as (
  select c.id, c.slot_group, c.holdout, c.dnd, c.consent_status, c.suppressed_reason, c.pause_until,
         c.in_sales_conversation, c.created_at, c.last_open_at, s.last_reply_at,
         (p_as_of at time zone c.timezone)::date as ld
  from app.contacts c
  left join app.contact_state s on s.contact_id = c.id
), touches as (
  select b.id,
         count(d.id) filter (where d.slot_date between b.ld - 6 and b.ld - 1) as prior_6d,
         coalesce(bool_or(d.slot_date = b.ld), false)                    as today,
         max(d.slot_date) filter (where d.slot_date < b.ld)              as last_date
  from base b
  left join app.drafts d on d.contact_id = b.id and d.approval_state in ('pending','approved')
  group by b.id
), st as (
  select b.*, t.prior_6d, t.today, t.last_date,
         extract(isodow from b.ld)::int as dow,
         case
           when b.dnd or b.consent_status <> 'opted_in' or b.suppressed_reason is not null then 'suppressed'
           when b.holdout then 'holdout'
           when (b.pause_until is not null and b.pause_until > p_as_of)
             or b.in_sales_conversation
             or (b.last_reply_at is not null and b.last_reply_at > p_as_of - interval '72 hours') then 'paused'
           when coalesce(b.last_open_at, b.created_at) < p_as_of - interval '21 days' then 'reduced'
           else 'active'
         end as state
  from base b join touches t on t.id = b.id
), rules as (
  select st.*,
         (slot_group = 'A' and dow in (1,3,5)) or (slot_group = 'B' and dow in (2,4,6)) as slot_day,
         case when state = 'active' then 3 else 1 end as cap,
         case when state = 'active' then 2 else 7 end as gap_days
  from st
)
select id, ld, state,
       state in ('active','reduced') and slot_day and not today and prior_6d < cap
         and (last_date is null or ld - last_date >= gap_days),
       case
         when state not in ('active','reduced') then state
         when not slot_day then 'not_slot_day'
         when today then 'already_drafted_today'
         when prior_6d >= cap then 'weekly_cap'
         when last_date is not null and ld - last_date < gap_days then 'min_gap'
         else 'eligible'
       end
from rules;
$$;

-- ---------------------------------------------------------------- human review (the ONLY path to approval)
create or replace function app.review_draft(p_draft_id uuid, p_decision text, p_reviewer text,
                                            p_note text default null, p_subject text default null,
                                            p_body text default null)
returns text
language plpgsql security definer
set search_path = pg_catalog, app
as $$
declare d app.drafts%rowtype;
begin
  if p_decision not in ('approved','rejected') then raise exception 'invalid decision: %', p_decision; end if;
  if p_reviewer is null or length(trim(p_reviewer)) = 0 then raise exception 'reviewer is required'; end if;
  select * into d from app.drafts where id = p_draft_id for update;
  if not found then raise exception 'draft not found'; end if;
  if d.approval_state <> 'pending' then raise exception 'draft already %', d.approval_state; end if;

  update app.drafts
     set approval_state = p_decision, reviewer = trim(p_reviewer), reviewed_at = now(), review_note = p_note,
         subject   = coalesce(p_subject, subject),
         body_text = coalesce(p_body, body_text),
         edited    = coalesce(p_subject <> d.subject, false) or coalesce(p_body <> d.body_text, false)
   where id = p_draft_id;

  -- feed the decision into the contact's persistent memory
  update app.contact_state
     set memory = jsonb_set(memory, '{reviews}',
                    coalesce(memory -> 'reviews', '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
                      'draft_id', d.id, 'decision', p_decision, 'email_type', d.email_type, 'angle', d.angle,
                      'offer_id', d.used_offer_id, 'note', p_note, 'at', now())), true),
         updated_at = now()
   where contact_id = d.contact_id;

  insert into app.audit_log (actor, action, entity, entity_id, detail)
  values ('user', 'review_' || p_decision, 'draft', d.id::text,
          jsonb_build_object('reviewer', trim(p_reviewer), 'note', p_note));
  return p_decision;
end $$;

-- ---------------------------------------------------------------- send state machine (outbox)
-- Each function is ONE short transaction. The provider call happens between reserve_send and
-- record_send_result with no transaction open.
--   reserve_send:        (none|retryable) -> sending          re-checks controls, approval, consent, cadence
--   record_send_result:  sending -> sent | unknown | retryable | failed
--   reconcile_send:      unknown -> sent (found) | retryable (confirmed absent after min age) | unknown
create or replace function app._mark_sent(p_send_id uuid, p_provider_message_id text)
returns void
language plpgsql security definer
set search_path = pg_catalog, app
as $$
declare s app.sends%rowtype; d app.drafts%rowtype; k text;
begin
  update app.sends set status = 'sent', provider_message_id = coalesce(p_provider_message_id, provider_message_id),
         sent_at = now(), updated_at = now(), last_error = null
   where id = p_send_id returning * into s;
  select * into d from app.drafts where id = s.draft_id;
  update app.contacts set last_touch_at = now() where id = s.contact_id;
  -- exposures are recorded only here, i.e. only for emails actually sent
  foreach k in array d.used_kb_item_ids loop
    insert into app.exposures (contact_id, send_id, kb_item_id, exposed_at) values (s.contact_id, s.id, k, now());
  end loop;
  if d.used_offer_id is not null then
    insert into app.exposures (contact_id, send_id, offer_id, exposed_at) values (s.contact_id, s.id, d.used_offer_id, now());
  end if;
  insert into app.audit_log (actor, action, entity, entity_id, detail)
  values ('system', 'send_sent', 'send', s.id::text, jsonb_build_object('provider_message_id', s.provider_message_id));
end $$;

create or replace function app.reserve_send(p_draft_id uuid, p_provider text default 'none')
returns table (send_id uuid, tracking_token text, status text, attempts integer, decision text)
language plpgsql security definer
set search_path = pg_catalog, app
as $$
#variable_conflict use_column
declare ctl app.controls%rowtype; d app.drafts%rowtype; c app.contacts%rowtype; s app.sends%rowtype;
        k text; n7 integer; last_ts timestamptz;
begin
  select * into ctl from app.controls where tenant_id = app.current_tenant_id();
  if not found or ctl.emergency_stop or not ctl.send_enabled then
    insert into app.audit_log (actor, action, entity, entity_id, detail)
    values ('system', 'send_blocked', 'draft', p_draft_id::text, jsonb_build_object('reason', 'controls'));
    return query select null::uuid, null::text, null::text, null::integer, 'blocked:controls'; return;
  end if;

  select * into d from app.drafts where id = p_draft_id for update;
  if not found then return query select null::uuid, null::text, null::text, null::integer, 'blocked:not_found'; return; end if;
  if d.approval_state <> 'approved' then
    return query select null::uuid, null::text, null::text, null::integer, 'blocked:not_approved'; return;
  end if;

  select * into c from app.contacts where id = d.contact_id for update;
  if c.dnd or c.consent_status <> 'opted_in' or c.suppressed_reason is not null or c.holdout then
    return query select null::uuid, null::text, null::text, null::integer, 'blocked:contact_not_sendable'; return;
  end if;
  if (c.pause_until is not null and c.pause_until > now()) or c.in_sales_conversation then
    return query select null::uuid, null::text, null::text, null::integer, 'blocked:contact_paused'; return;
  end if;

  k := d.contact_id::text || ':' || d.slot_date::text;
  select * into s from app.sends where idempotency_key = k for update;
  if found then
    if s.status = 'retryable' then
      update app.sends set status = 'sending', attempts = app.sends.attempts + 1, updated_at = now(), last_error = null
       where id = s.id returning * into s;
      return query select s.id, s.tracking_token, s.status, s.attempts, 'retry'; return;
    end if;
    return query select s.id, s.tracking_token, s.status, s.attempts, 'exists:' || s.status; return;
  end if;

  select count(*), max(reserved_at) into n7, last_ts from app.sends
   where contact_id = d.contact_id and app.sends.status in ('sending','sent','unknown')
     and reserved_at > now() - interval '7 days';
  if n7 >= 3 then return query select null::uuid, null::text, null::text, null::integer, 'blocked:weekly_cap'; return; end if;
  if last_ts is not null and last_ts > now() - interval '40 hours' then
    return query select null::uuid, null::text, null::text, null::integer, 'blocked:min_gap'; return;
  end if;

  begin
    insert into app.sends (draft_id, contact_id, idempotency_key, tracking_token, status, provider)
    values (d.id, d.contact_id, k, gen_random_uuid()::text, 'sending', p_provider) returning * into s;
  exception when unique_violation then
    return query select null::uuid, null::text, null::text, null::integer, 'exists:concurrent'; return;
  end;
  insert into app.audit_log (actor, action, entity, entity_id, detail)
  values ('system', 'send_reserved', 'send', s.id::text, jsonb_build_object('draft_id', d.id));
  return query select s.id, s.tracking_token, s.status, s.attempts, 'reserved';
end $$;

create or replace function app.record_send_result(p_send_id uuid, p_outcome text,
                                                  p_provider_message_id text default null,
                                                  p_error text default null)
returns text
language plpgsql security definer
set search_path = pg_catalog, app
as $$
declare s app.sends%rowtype; new_status text;
begin
  if p_outcome not in ('sent','unknown','rejected') then raise exception 'invalid outcome: %', p_outcome; end if;
  select * into s from app.sends where id = p_send_id for update;
  if not found then raise exception 'send not found'; end if;
  if s.status <> 'sending' then return 'ignored:' || s.status; end if;
  if p_outcome = 'sent' then
    perform app._mark_sent(p_send_id, p_provider_message_id); return 'sent';
  end if;
  -- 'unknown' = timeout / ambiguous response: the provider MAY have accepted it. Never retry blindly.
  -- 'rejected' = provider definitively refused before accepting (e.g. 4xx validation): safe to retry.
  new_status := case when p_outcome = 'unknown' then 'unknown'
                     when s.attempts >= 3 then 'failed' else 'retryable' end;
  update app.sends set status = new_status, last_error = p_error, updated_at = now() where id = p_send_id;
  insert into app.audit_log (actor, action, entity, entity_id, detail)
  values ('system', 'send_' || new_status, 'send', s.id::text, jsonb_build_object('error', p_error));
  return new_status;
end $$;

create or replace function app.reconcile_send(p_send_id uuid, p_found boolean,
                                              p_provider_message_id text default null,
                                              p_min_age interval default interval '15 minutes')
returns text
language plpgsql security definer
set search_path = pg_catalog, app
as $$
declare s app.sends%rowtype;
begin
  select * into s from app.sends where id = p_send_id for update;
  if not found then raise exception 'send not found'; end if;
  if s.status <> 'unknown' then return 'ignored:' || s.status; end if;
  if p_found then perform app._mark_sent(p_send_id, p_provider_message_id); return 'sent'; end if;
  if s.updated_at > now() - p_min_age then return 'too_early'; end if;
  update app.sends set status = case when attempts >= 3 then 'failed' else 'retryable' end, updated_at = now()
   where id = p_send_id returning * into s;
  insert into app.audit_log (actor, action, entity, entity_id, detail)
  values ('system', 'send_reconciled_absent', 'send', s.id::text, jsonb_build_object('status', s.status));
  return s.status;
end $$;

-- ---------------------------------------------------------------- function ownership + execute grants
alter function app.contact_cadence(timestamptz) owner to brand_ai_owner;
alter function app.review_draft(uuid, text, text, text, text, text) owner to brand_ai_owner;
alter function app._mark_sent(uuid, text) owner to brand_ai_owner;
alter function app.reserve_send(uuid, text) owner to brand_ai_owner;
alter function app.record_send_result(uuid, text, text, text) owner to brand_ai_owner;
alter function app.reconcile_send(uuid, boolean, text, interval) owner to brand_ai_owner;

revoke all on function app.contact_cadence(timestamptz), app.review_draft(uuid, text, text, text, text, text),
                       app._mark_sent(uuid, text), app.reserve_send(uuid, text),
                       app.record_send_result(uuid, text, text, text),
                       app.reconcile_send(uuid, boolean, text, interval) from public;
grant execute on function app.contact_cadence(timestamptz), app.review_draft(uuid, text, text, text, text, text),
                          app.reserve_send(uuid, text), app.record_send_result(uuid, text, text, text),
                          app.reconcile_send(uuid, boolean, text, interval) to brand_ai_app;
-- app._mark_sent is internal: no grant.
