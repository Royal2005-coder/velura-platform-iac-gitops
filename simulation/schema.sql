create table if not exists runs(job text primary key, cycle int not null, day date not null, report jsonb not null, unique(cycle,day));
create table if not exists models(version text primary key, payload bytea not null);
create table if not exists decisions(
 job text not null references runs on delete cascade, cycle int not null, auth_id text not null, card_id text not null,
 auth_ts timestamp not null, received_ts timestamp not null, amount_vnd bigint not null check(amount_vnd>0),
 currency text not null, channel text not null, score double precision not null check(score between 0 and 1),
 decision text not null check(decision in ('approve','step_up','decline')), version text not null references models,
 primary key(cycle,auth_id));
create index if not exists decisions_job on decisions(job);
create table if not exists alerts(job text references runs on delete cascade, session_id text, kind text not null, primary key(job,session_id));
create or replace view gold_daily as select job,decision,count(*) as n,sum(amount_vnd) as amount_vnd from decisions group by job,decision;
