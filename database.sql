-- SmartoAI | run this whole script once in a dedicated Supabase project.
-- database.sql is an identical copy. This script may be run again.
begin;

create table if not exists public.profiles (
  id uuid primary key references auth.users(id) on delete cascade,
  seeded boolean not null default false,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now()
);

create table if not exists public.agents (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  name text not null check (length(name) between 1 and 64),
  role text not null check (length(role) between 1 and 80),
  description text not null default '',
  system_prompt text not null,
  provider text not null check (provider in ('groq','gemini','openrouter','cloudflare')),
  model text not null,
  temperature real not null check (temperature between 0 and 1),
  max_tokens integer not null check (max_tokens between 128 and 4096),
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique(user_id,id)
);

create table if not exists public.teams (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  name text not null check (length(name) between 1 and 64),
  description text not null default '',
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  unique(user_id,id)
);

create table if not exists public.team_members (
  user_id uuid not null,
  team_id uuid not null,
  agent_id uuid not null,
  responsibility text not null default '',
  provider text,
  model text,
  position integer not null,
  created_at timestamptz not null default now(),
  primary key(team_id,agent_id),
  foreign key(user_id,team_id) references public.teams(user_id,id) on delete cascade,
  foreign key(user_id,agent_id) references public.agents(user_id,id) on delete cascade,
  check ((provider is null) = (model is null))
);
create index if not exists member_owner_agent on public.team_members(user_id,agent_id);

create table if not exists public.workflows (
  id uuid primary key default gen_random_uuid(),
  user_id uuid not null references public.profiles(id) on delete cascade,
  team_id uuid,
  prompt text not null,
  mode text not null check (mode in ('sequential','parallel','hierarchical','conditional','consensus')),
  status text not null check (status in ('pending','running','completed','failed','cancelled')),
  result text,
  error text,
  budget jsonb not null,
  created_at timestamptz not null default now(),
  updated_at timestamptz not null default now(),
  finished_at timestamptz,
  unique(user_id,id),
  foreign key(user_id,team_id) references public.teams(user_id,id) on delete set null (team_id)
);
create index if not exists workflow_history on public.workflows(user_id,created_at desc);

create table if not exists public.workflow_tasks (
  id uuid primary key,
  user_id uuid not null,
  workflow_id uuid not null,
  agent_id uuid,
  agent_name text not null,
  role text not null,
  kind text not null,
  assignment text not null,
  position integer not null,
  status text not null check (status in ('pending','running','completed','failed','retrying','cancelled','skipped')),
  input text,
  output text,
  error text,
  created_at timestamptz not null,
  started_at timestamptz,
  finished_at timestamptz,
  unique(user_id,workflow_id,id),
  foreign key(user_id,workflow_id) references public.workflows(user_id,id) on delete cascade,
  foreign key(user_id,agent_id) references public.agents(user_id,id) on delete set null (agent_id)
);

create table if not exists public.task_dependencies (
  user_id uuid not null,
  workflow_id uuid not null,
  task_id uuid not null,
  depends_on uuid not null,
  created_at timestamptz not null default now(),
  primary key(task_id,depends_on),
  check(task_id <> depends_on),
  foreign key(user_id,workflow_id,task_id) references public.workflow_tasks(user_id,workflow_id,id) on delete cascade,
  foreign key(user_id,workflow_id,depends_on) references public.workflow_tasks(user_id,workflow_id,id) on delete cascade
);
create index if not exists dependency_run on public.task_dependencies(user_id,workflow_id,depends_on);

create table if not exists public.agent_executions (
  id uuid primary key,
  user_id uuid not null,
  workflow_id uuid not null,
  task_id uuid not null,
  agent_name text not null,
  agent_id uuid,
  input text not null,
  output text,
  status text not null,
  error text,
  created_at timestamptz not null,
  finished_at timestamptz,
  duration_ms integer,
  unique(user_id,workflow_id,id),
  foreign key(user_id,agent_id) references public.agents(user_id,id) on delete set null (agent_id),
  foreign key(user_id,workflow_id,task_id) references public.workflow_tasks(user_id,workflow_id,id) on delete cascade
);

create table if not exists public.agent_messages (
  id uuid primary key,
  user_id uuid not null,
  workflow_id uuid not null,
  source_id uuid not null,
  target_id uuid not null,
  content text not null,
  created_at timestamptz not null,
  foreign key(user_id,workflow_id,source_id) references public.workflow_tasks(user_id,workflow_id,id) on delete cascade,
  foreign key(user_id,workflow_id,target_id) references public.workflow_tasks(user_id,workflow_id,id) on delete cascade
);
create index if not exists message_run on public.agent_messages(user_id,workflow_id,created_at);

create table if not exists public.execution_logs (
  id uuid primary key,
  user_id uuid not null,
  workflow_id uuid not null,
  task_id uuid,
  message text not null,
  created_at timestamptz not null,
  foreign key(user_id,workflow_id) references public.workflows(user_id,id) on delete cascade,
  foreign key(user_id,workflow_id,task_id) references public.workflow_tasks(user_id,workflow_id,id) on delete cascade
);
create index if not exists log_run on public.execution_logs(user_id,workflow_id,created_at);

create table if not exists public.provider_usage (
  id uuid primary key,
  user_id uuid not null references public.profiles(id) on delete cascade,
  workflow_id uuid,
  execution_id uuid,
  provider text not null,
  model text not null,
  duration_ms integer not null check (duration_ms>=0),
  success boolean not null,
  fallback boolean not null,
  tokens integer check (tokens>=0),
  error text,
  created_at timestamptz not null default now(),
  check ((workflow_id is null) = (execution_id is null)),
  foreign key(user_id,workflow_id,execution_id) references public.agent_executions(user_id,workflow_id,id) on delete cascade
);
create index if not exists usage_run on public.provider_usage(user_id,workflow_id,created_at);

-- Authenticated clients may only read their own records. Only the verified
-- backend may mutate data, submit telemetry or initialize templates.
do $$
declare t text;
begin
  foreach t in array array['profiles','agents','teams','team_members','workflows',
    'workflow_tasks','task_dependencies','agent_executions','agent_messages','execution_logs','provider_usage']
  loop
    execute format('alter table public.%I enable row level security',t);
    execute format('revoke all on public.%I from public, anon, authenticated',t);
    execute format('grant select on public.%I to authenticated',t);
    execute format('grant select, insert, update, delete on public.%I to service_role',t);
    execute format('drop policy if exists smarto_read_own on public.%I',t);
    execute format('create policy smarto_read_own on public.%I for select to authenticated using ((select auth.uid()) = %I)',
      t,case when t='profiles' then 'id' else 'user_id' end);
  end loop;
end $$;

-- Replace a team's membership in the same transaction as its metadata.
create or replace function public.smarto_team(owner_id uuid, item jsonb)
returns uuid language plpgsql security invoker set search_path = '' as $$
declare tid uuid := (item->>'id')::uuid;
begin
  if tid is null then
    insert into public.teams(user_id,name,description)
      values(owner_id,item->>'name',item->>'description') returning id into tid;
  else
    update public.teams set name=item->>'name',description=item->>'description',updated_at=now()
      where user_id=owner_id and id=tid;
    if not found then raise exception 'Unknown team'; end if;
    delete from public.team_members where user_id=owner_id and team_id=tid;
  end if;
  insert into public.team_members(user_id,team_id,agent_id,responsibility,provider,model,position)
    select owner_id,tid,(m->>'agent_id')::uuid,coalesce(m->>'responsibility',''),m->>'provider',m->>'model',n
    from jsonb_array_elements(item->'members') with ordinality as x(m,n);
  return tid;
end $$;

create or replace function public.smarto_init(owner_id uuid, presets jsonb, groups_list jsonb)
returns void language plpgsql security invoker set search_path = '' as $$
declare item jsonb;
begin
  insert into public.profiles(id) values(owner_id) on conflict do nothing;
  if jsonb_array_length(presets)=0 then return; end if;
  update public.profiles set seeded=true,updated_at=now() where id=owner_id and not seeded;
  if not found then return; end if;
  insert into public.agents(user_id,id,name,role,description,system_prompt,provider,model,temperature,max_tokens)
    select owner_id,a.id,a.name,a.role,a.description,a.system_prompt,a.provider,a.model,a.temperature,a.max_tokens
    from jsonb_populate_recordset(null::public.agents,presets) a;
  for item in select * from jsonb_array_elements(groups_list) loop
    perform public.smarto_team(owner_id,item);
  end loop;
end $$;

-- Atomic checkpoint. Only the backend can invoke it. IDs and ownership are
-- constrained by composite foreign keys, including both ends of each edge.
create or replace function public.smarto_save(owner_id uuid, run_id uuid, snapshot jsonb)
returns void language plpgsql security invoker set search_path = '' as $$
declare w jsonb := snapshot->'workflow';
begin
  update public.workflows set status=w->>'status', result=w->>'result', error=w->>'error',
    finished_at=(w->>'finished_at')::timestamptz, updated_at=now()
    where user_id=owner_id and id=run_id;
  if not found then raise exception 'Unknown workflow'; end if;
  insert into public.workflow_tasks
    select t.id,owner_id,run_id,t.agent_id,t.agent_name,t.role,t.kind,t.assignment,t.position,t.status,
      t.input,t.output,t.error,t.created_at,t.started_at,t.finished_at
      from jsonb_populate_recordset(null::public.workflow_tasks,snapshot->'tasks') t
    on conflict(id) do update set agent_id=excluded.agent_id,agent_name=excluded.agent_name,role=excluded.role,
      assignment=excluded.assignment,status=excluded.status,input=excluded.input,output=excluded.output,
      error=excluded.error,started_at=excluded.started_at,finished_at=excluded.finished_at
      where workflow_tasks.user_id=owner_id and workflow_tasks.workflow_id=run_id;
  insert into public.task_dependencies(user_id,workflow_id,task_id,depends_on)
    select owner_id,run_id,(t->>'id')::uuid,d::uuid from jsonb_array_elements(snapshot->'tasks') t,
      lateral jsonb_array_elements_text(t->'deps') as d on conflict do nothing;
  insert into public.agent_executions
    select e.id,owner_id,run_id,e.task_id,e.agent_name,e.agent_id,e.input,e.output,e.status,e.error,e.created_at,e.finished_at,e.duration_ms
      from jsonb_populate_recordset(null::public.agent_executions,snapshot->'executions') e
    on conflict(id) do update set status=excluded.status,output=excluded.output,error=excluded.error,
      finished_at=excluded.finished_at,duration_ms=excluded.duration_ms
      where agent_executions.user_id=owner_id and agent_executions.workflow_id=run_id;
  insert into public.agent_messages
    select m.id,owner_id,run_id,m.source_id,m.target_id,m.content,m.created_at
      from jsonb_populate_recordset(null::public.agent_messages,snapshot->'messages') m on conflict do nothing;
  insert into public.execution_logs
    select l.id,owner_id,run_id,l.task_id,l.message,l.created_at
      from jsonb_populate_recordset(null::public.execution_logs,snapshot->'logs') l on conflict do nothing;
  insert into public.provider_usage
    select u.id,owner_id,run_id,u.execution_id,u.provider,u.model,u.duration_ms,u.success,u.fallback,u.tokens,u.error,u.created_at
      from jsonb_populate_recordset(null::public.provider_usage,snapshot->'usage') u on conflict do nothing;
end $$;

create or replace function public.smarto_stats(owner_id uuid)
returns jsonb language sql stable security invoker set search_path = '' as $$
  select jsonb_build_object(
    'agents',(select count(*) from public.agents where user_id=owner_id),
    'workflows',count(*),'completed',count(*) filter(where status='completed'),
    'failed',count(*) filter(where status='failed'),
    'tasks',(select count(*) from public.workflow_tasks where user_id=owner_id and status='completed'),
    'providers',coalesce((select jsonb_agg(p) from (
      select provider,count(*) as calls,count(*) filter(where success) as successes,
        count(*) filter(where fallback) as fallbacks,round(avg(duration_ms)) as latency,
        sum(tokens) as tokens,count(tokens) as reported
      from public.provider_usage where user_id=owner_id group by provider order by provider
    ) p),'[]'::jsonb),
    'responses',coalesce((select jsonb_agg(a) from (
      select agent_name,agent_id,count(*) as executions,round(avg(duration_ms)) as latency
      from public.agent_executions where user_id=owner_id and status='completed'
      group by agent_id,agent_name order by agent_name
    ) a),'[]'::jsonb)
  ) from public.workflows where user_id=owner_id
$$;

revoke all on function public.smarto_team(uuid,jsonb),public.smarto_init(uuid,jsonb,jsonb),
  public.smarto_save(uuid,uuid,jsonb),public.smarto_stats(uuid) from public,anon,authenticated;
grant execute on function public.smarto_team(uuid,jsonb),public.smarto_init(uuid,jsonb,jsonb),
  public.smarto_save(uuid,uuid,jsonb),public.smarto_stats(uuid) to service_role;

-- A stopped single-worker process cannot resume its old asyncio tasks.
create or replace function public.smarto_recover(owner_id uuid, before_time timestamptz)
returns void language plpgsql security invoker set search_path = '' as $$
begin
  update public.workflows set status='failed',error='Local server stopped before completion',
    finished_at=now(),updated_at=now()
    where user_id=owner_id and created_at<before_time and status in ('pending','running');
  update public.workflow_tasks set status='cancelled',finished_at=now()
    where user_id=owner_id and created_at<before_time and status in ('pending','running','retrying')
    and workflow_id in (select id from public.workflows where user_id=owner_id and status='failed');
  update public.agent_executions set status='cancelled',finished_at=now()
    where user_id=owner_id and created_at<before_time and status='running'
    and workflow_id in (select id from public.workflows where user_id=owner_id and status='failed');
end $$;
revoke all on function public.smarto_recover(uuid,timestamptz) from public,anon,authenticated;
grant execute on function public.smarto_recover(uuid,timestamptz) to service_role;

-- Anonymous trials store hashed browser IDs and aggregate daily counts only.
create table if not exists public.smarto_guest_budget (
  id text primary key,
  used integer not null default 0 check (used>=0),
  updated_at timestamptz not null default now()
);
create index if not exists guest_expiry on public.smarto_guest_budget(updated_at);
alter table public.smarto_guest_budget enable row level security;
revoke all on public.smarto_guest_budget from public,anon,authenticated;
grant select,insert,update,delete on public.smarto_guest_budget to service_role;

create or replace function public.smarto_guest_quota(guest_key text, consume boolean, daily_max integer)
returns integer language plpgsql security invoker set search_path='' as $$
declare
  day_key text := 'day-' || (now() at time zone 'utc')::date::text;
  n integer;
begin
  if guest_key is null or guest_key !~ '^[a-f0-9]{64}$' then raise exception 'Invalid guest'; end if;
  if not consume then
    return 3-coalesce((select used from public.smarto_guest_budget where id=guest_key),0);
  end if;
  -- Always lock the daily row first, including across simultaneous submissions.
  insert into public.smarto_guest_budget (id) values (day_key) on conflict do nothing;
  select used into n from public.smarto_guest_budget where id=day_key for update;
  if n>=daily_max then return -2; end if;
  insert into public.smarto_guest_budget as b (id,used) values (guest_key,1)
    on conflict(id) do update set used=b.used+1,updated_at=now() where b.used<3
    returning used into n;
  if not found then return -1; end if;
  update public.smarto_guest_budget set used=used+1,updated_at=now() where id=day_key;
  delete from public.smarto_guest_budget where updated_at<now()-interval '401 days';
  return 3-n;
end $$;
revoke all on function public.smarto_guest_quota(text,boolean,integer) from public,anon,authenticated;
grant execute on function public.smarto_guest_quota(text,boolean,integer) to service_role;

notify pgrst, 'reload schema';
commit;
