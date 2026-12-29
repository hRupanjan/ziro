"""Programmatic tool calling (F60): the model writes Python that calls ziro's tools.

``runtime`` runs one script and is the only module that knows the interpreter (the optional
``code`` extra); ``stubs`` turns tools into the typed functions a script is checked against.
"""
