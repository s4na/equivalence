# Equivalence guides

**English** · [日本語](README.ja.md) · [Project overview](../README.md)

Run commands from the repository root. For a first look, [try the two small examples](../README.md#try-it).

## Choose a starting point

| I want to… | Guide |
| --- | --- |
| Try both versions of a shop | [Start the demo](../demo/README.md) · [Test the store APIs and price updates](store.md) |
| Find a number that gives different answers | [Compare calculations and check the supported range](compare.md) |
| See which inputs reach the database and the response | [List routes and trace Rails source](source.md) |
| Check callbacks and effects outside a response | [Inspect Rails features and observe actual dispatch](rails.md) |
| Check what arrived at a webhook or mail server | [Receive HTTP and SMTP deliveries](delivery.md) |
| Compare background work across restarts and time zones | [Find batches, compare schedules and replay deliveries](batches.md) |
| Find calls that the source analysis missed | [Check predictions against recordings](reconcile.md) |
| Compare two running servers, saved responses or screenshots | [Runtime checks and exit codes](runtime.md) |

## Inspect a difference

1. [Trace a request through both apps](follow.md) to find where they part ways.
2. [Record MySQL, Redis and OpenSearch](record.md) to compare calls and stored values.
3. [Check jobs and concurrent updates](jobs.md) if work continues after the response.
4. [Compare endpoint graphs](graphs.md) when you already have exports or event traces.

Use isolated test data for live checks. Keep recordings private.

## Contribute

[Development and tests](development.md) · [Project rules](../AGENTS.md) · [Plan and evaluation results in Japanese](../PLAN.md)
