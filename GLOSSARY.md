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
The release maturity of an entry's framework version: `stable`, `beta` or `dev`.
_Avoid_: Track, stability level

**Profile**:
A set of rules for how an entry may be built and tuned, within which results are comparable.
_Avoid_: Mode, category

**Qualifying**:
Having passed the compliance suite, and so eligible to appear in official results.
_Avoid_: Valid, approved

**Official run**:
A benchmark execution that follows the measurement protocol on the documented, otherwise idle benchmark machine.
_Avoid_: Real run, production run

**Database-limited result**:
A result where the database saturated before the entry did, so it does not show the entry's own limit.
_Avoid_: Failed run, capped result
