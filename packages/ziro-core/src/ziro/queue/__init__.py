"""F13 Chat Queue — durable cross-thread worker queue + in-memory inflight buffer.

``inflight.py`` holds the per-thread, in-memory ``InflightBuffer`` (level a:
keystrokes typed during a turn, drained FIFO at the turn boundary). ``worker.py``
holds the store-mirrored ``JobRegistry`` + bounded ``WorkerPool`` (level b:
background ``build_graph`` invocations on their own threads, surviving restart via
the ``("jobs", user_id)`` store namespace). ``models.py`` carries the JSON
round-trippable ``QueuedJob`` / ``JobStatus`` and the per-agent ``QueueConfig``.
"""
