"""Programmatic tool calling (F60): the model writes Python that calls ziro's tools.

``config`` is the ``code`` setting and what other modules may import cheaply; ``runtime`` runs one script and is the
only module that knows the interpreter (the optional ``code`` extra); ``stubs`` turns tools into the typed functions a
script is checked against; ``bridge`` runs a script's calls; ``tool`` is ``run_code`` itself.
"""
