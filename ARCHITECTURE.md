# Architecture note: scaling to 5M records per tenant

**The constraint is ingestion, not storage.** The source has no `updated_since`, so every refresh is a full pull. 5M records is 50,000 pages. At the 4 requests per second client limit that takes about 3.5 hours, so a 10-minute cycle cannot work at this size.

**Design**
- A scheduler enqueues one pull per tenant. A lease prevents overlapping pulls.
- Each pull fans out into page jobs on a durable queue (SQS or Redis Streams), partitioned by tenant.
- Workers fetch through one shared token bucket per source. A 429 slows the whole pool, with jittered backoff.
- Backpressure: the queue is bounded. Workers write batches of about 1,000 rows with idempotent event-time upserts and acknowledge only after commit. If the database slows, unacknowledged messages accumulate, the scheduler stops enqueuing for that tenant, and fetching pauses. Pages that keep failing go to a dead-letter queue and the pull is marked `partial`.
- Duplicates, retries and out-of-order pages are harmless, because merges depend on event time and content hash, never arrival order.
- To shorten pulls: pull high-risk practices more often, run per-practice pulls in parallel within the shared limit, or get a source change feed.
- Postgres partitioned by tenant (about 10 GB per tenant), read replicas for the API, row-level security for tenant scope. Primary-key lookups stay well under 200 ms.

**What SQLite gives up.** One writer and one process: no horizontal scaling, replicas, partitioning or row-level security. On Render's free tier the disk is also ephemeral. Members rebuild from the bundled files at start, but outcomes recorded after deploy are lost on restart. Postgres or a persistent volume removes that limit, and the `MemberStore` interface keeps the swap to a driver change.
