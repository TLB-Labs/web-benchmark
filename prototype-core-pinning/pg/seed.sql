create table items(id bigint primary key, org int not null, name text not null, cents bigint not null);
insert into items select g,(g%200)+1,'item '||md5(g::text),g*7 from generate_series(1,200000) g;
create index on items(org,id);
vacuum analyze items;
