"""F53: OS sandbox backends for the ``run_shell`` tool.

The shell asks a backend to wrap a command; the backend owns the boundary. Two
backends exist: ``template`` (today's ``sandbox_launcher`` string) and, from
task 3 on, ``srt``. ``select.resolve_backend`` is the only place that chooses.
"""
