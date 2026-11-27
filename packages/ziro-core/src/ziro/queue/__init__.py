"""F13/F58 Chat Queue — durable cross-thread worker queue + one session queue.

``session.py`` holds ``SessionQueue`` (the one ordered queue a front-end drains at
a turn boundary: steers, typed lines, subagent re-invokes and monitor wakes) and
its per-turn ``TurnSteers`` handle. ``worker.py`` holds the store-mirrored
``JobRegistry`` + bounded ``WorkerPool`` (level b: background ``build_graph``
invocations on their own threads, surviving restart via the ``("jobs", user_id)``
store namespace). ``models.py`` carries the JSON round-trippable ``QueuedJob`` /
``JobStatus`` and the per-agent ``QueueConfig``.
"""
