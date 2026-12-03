create table probe_events (
    seq bigint generated always as identity primary key,
    job text not null,
    worker text not null,
    event text not null,
    at timestamptz not null default clock_timestamp()
);
create table probe_effects (job text primary key);
create table probe_attempt_budgets (job text primary key, starts bigint not null);
create table probe_tally (singleton boolean primary key default true, writes int not null);
insert into probe_tally (writes) values (0);

create function probe_event(key text, host text, kind text) returns void language sql as $$
    insert into probe_events (job, worker, event) values (key, host, kind);
$$;

create function probe_start(key text, host text) returns bigint language plpgsql as $$
declare
    attempt bigint;
begin
    perform probe_event(key, host, 'start');
    insert into probe_effects (job) values (key) on conflict do nothing;
    if found then
        update probe_tally set writes = writes + 1;
        perform probe_event(key, host, 'effect');
    else
        perform probe_event(key, host, 'guarded');
    end if;
    select count(*) into attempt from probe_events where job = key and event = 'start';
    return attempt;
end;
$$;

create function probe_claim(key text, host text, budget bigint) returns bigint language plpgsql as $$
declare
    attempt bigint;
begin
    insert into probe_attempt_budgets (job, starts) values (key, 1)
    on conflict (job) do update set starts = probe_attempt_budgets.starts + 1
        where probe_attempt_budgets.starts < budget
    returning starts into attempt;
    if not found then
        perform probe_event(key, host, 'budget-exhausted');
        return 0;
    end if;
    perform probe_start(key, host);
    return attempt;
end;
$$;
