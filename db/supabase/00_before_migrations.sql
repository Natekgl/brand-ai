-- SUPABASE, run ONCE by a project admin in the SQL editor, BEFORE db/migrations/001..004.
-- Creates the two group roles the migrations use and lets the admin role assign ownership to brand_ai_owner
-- (Supabase's "postgres" role is not a superuser, so it must be a member of a role to make it an owner).
-- Neither role can log in, neither bypasses RLS.
do $$
begin
  if not exists (select 1 from pg_roles where rolname = 'brand_ai_owner') then
    create role brand_ai_owner nologin;
  end if;
  if not exists (select 1 from pg_roles where rolname = 'brand_ai_app') then
    create role brand_ai_app nologin;
  end if;
end $$;
grant brand_ai_owner to current_user;
