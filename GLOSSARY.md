# Web Benchmark

Compares programming languages, frameworks and runtimes through implementations of one realistic business application.

## Language

**Implementation**:
One codebase that provides the application using a particular framework.
_Avoid_: App, port, version

**Entry**:
An implementation at an exact framework version or commit, on a particular runtime.
_Avoid_: Contender, variant, target

**Channel**:
The release maturity of an entry's framework version: `stable` (a published release), `beta` (a published release its upstream marks as a prerelease) or `dev` (unreleased upstream source pinned to a commit).
_Avoid_: Track, stability level

**Source record**:
The cited evidence behind an implementation's or entry's production choices, including where it departs from defaults and its known limitations.
_Avoid_: Stack notes, review status

**Profile**:
A set of rules for how an entry may be built and tuned, within which results are comparable.
_Avoid_: Mode, category

**Qualifying**:
Said of an entry that passed every required case of the compliance suite for a given frozen configuration, making that configuration eligible for an official run and official results.
_Avoid_: Valid, approved

**Frozen configuration**:
The exact reviewed inputs and effective settings selected for an entry at one profile and resource allocation.
_Avoid_: Tuning winner, deployment defaults

**Official run**:
A benchmark execution that follows the measurement protocol on the documented, otherwise idle benchmark machine.
_Avoid_: Real run, production run

**Idiomatic production**:
The profile in which each entry is built and run the way its stack's documentation says to run it in production, under one shared contract and one equal tuning budget.
_Avoid_: Out-of-the-box, default, optimised

**Controlled-SQL**:
The profile in which every entry runs the same shared PostgreSQL statements and transaction boundaries for its own data access, so that framework and driver costs are isolated.
_Avoid_: Raw SQL mode, ORM benchmark

**Optimised**:
The profile in which an entry may add build, data-access and deployment tuning beyond idiomatic production, under the same contract, caps and measurement protocol.
_Avoid_: Unlimited tuning, anything goes

**Review kind**:
How an entry's implementation and configuration were assessed: by the human (PHP only) or by an independent agent checking cited primary sources.
_Avoid_: Channel, qualifying status

**Sustainable throughput**:
The highest fixed arrival rate, confirmed across repeated runs, at which an entry meets the latency, error and background-work objectives for a given workload and resource allocation.
_Avoid_: Peak throughput, max RPS

**Generator-limited result**:
A result where the load generator's calibrated ceiling, or its failure to deliver arrivals on time, stops the entry's own limit being found.
_Avoid_: Entry failure, maximum throughput

**Application compute estimate**:
The list price of the virtual machines an entry's application would need, sized from its measured CPU and memory at a stated arrival rate under a stated deployment assumption.
_Avoid_: Hosting bill, total cost of ownership, cost per request

**Dataset scale**:
A named size and shape of starting records and stored files, the same for every entry.
_Avoid_: Database size, profile

**Dataset revision**:
An unchanging version of one dataset scale's starting records and files, recorded with every official run that uses it.
_Avoid_: Snapshot version, seed version

**Arrival**:
One scheduled unit of load from the generator; in the capacity workload, one HTTP operation.
_Avoid_: User session, concurrent user, request (when the schedule is meant)

**Capacity workload**:
The fixed mix of operations, actors and target choices used to measure sustainable throughput and to compare entries at common rates.
_Avoid_: User journey, dataset scale, scenario

**Campaign**:
A planned set of official runs on the benchmark machine with one fixed entry roster, protocol, profile and dataset revision.
_Avoid_: Release, session

**Block**:
One repetition of a campaign's scheduled comparisons, sharing a workload seed and a seeded execution order.
_Avoid_: Batch, session

**Condition**:
One scheduled comparison: a capacity workload, dataset revision, resource allocation and offered arrival schedule.
_Avoid_: Cell, scenario

**Attempt**:
One execution of a condition for an entry within a block, including executions that end before measurement.
_Avoid_: Repetition, trial

**Phase**:
A timed part of an attempt, such as warm-up, a fixed-rate hold or queue drain.
_Avoid_: Stage, step

**Capacity bracket**:
The measured bounds on an entry's sustainable throughput for a workload and allocation, with the reason for any open end.
_Avoid_: Peak throughput, error bar

**Result publication**:
An unchanging edition of Web Benchmark's results and their evidence; several editions can cite the same campaign.
_Avoid_: Campaign, run

**Database-limited result**:
A result where the database saturated before the entry did, so it does not show the entry's own limit.
_Avoid_: Failed run, capped result

## Business application

**Organisation**:
A field-service business using the application, and the tenant that owns every record within it.
_Avoid_: Tenant, company, account

**User**:
A person with one account across the whole platform.
_Avoid_: Account, staff

**Membership**:
A user's place in one organisation, which work is assigned to.
_Avoid_: Team member, staff record

**Role**:
A named set of permissions belonging to one organisation, held by memberships.
_Avoid_: Group, user type

**Permission**:
One named ability from a fixed list that is the same in every organisation.
_Avoid_: Privilege, scope, ability

**Customer**:
A business or person an organisation does work for, who never signs in.
_Avoid_: Client, account

**Project**:
A body of work for one customer, with a budget. The benchmark itself is called Web Benchmark, never "the project", where the two could be confused.
_Avoid_: Job, contract

**Work order**:
A unit of agreed work within one project, made up of tasks.
_Avoid_: Job, ticket, order

**Task**:
One piece of work within a work order.
_Avoid_: To-do, item, step

**Comment**:
A flat note on a work order or task.
_Avoid_: Reply, message

**Attachment**:
A file belonging to a project, work order or task.
_Avoid_: Document, upload

**Activity record**:
One item in an organisation's activity log, stating who did what to which record.
_Avoid_: Log entry, audit entry, event

**Notification**:
A message to one membership about something that affects it.
_Avoid_: Alert

**Report**:
A file listing an organisation's closed work over a range of dates, prepared on request and visible only to the member who requested it.
_Avoid_: Export, dashboard

**Archived**:
Said of a customer or project that is read-only, hidden by default and can be restored.
_Avoid_: Deleted, inactive, soft-deleted

**Owner**:
The membership responsible for running a work order.
_Avoid_: Lead, manager

**Assignee**:
The membership that carries out a task.
_Avoid_: Worker, technician (a role name)

**Estimated value**:
The price of a task from its estimated minutes and hourly rate; a work order's is the sum over its tasks that are not cancelled.
_Avoid_: Cost, total

**Actual value**:
The price of finished work, from its actual minutes and hourly rate.
_Avoid_: Cost, spend

**Sign-off**:
The decision to close a completed work order; refusing it reopens chosen tasks.
_Avoid_: Approval (which lets a draft work order start)

**Work order number**:
A work order's permanent number within its organisation, issued in sequence from 1 with no gaps or reuse.
_Avoid_: Work order ID, ticket number

**Closed time**:
The moment a work order was closed by sign-off; its date in the organisation's time zone decides which reports include its work.
_Avoid_: Completion time, last updated time

**Committed value**:
The estimated value of every work order in a project that was ever approved, leaving out cancelled tasks but still counting done tasks in cancelled work orders.
_Avoid_: Actual value, spend

**Overdue**:
Said of a draft, approved or in-progress work order whose due date has passed in its organisation's time zone.
_Avoid_: Late, past due
