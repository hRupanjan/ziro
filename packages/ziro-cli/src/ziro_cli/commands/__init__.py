"""F14 — user slash-command surface (driver-loop layer, no graph change).

`registry` holds the declarative dispatch table (`Command`, `CommandRegistry`);
`session` holds the mutable `ChatSession` that session-control commands rebuild;
`builtins` registers the shipped commands. F11/F13/F12 register into the same
table via `registry.register(Command(...))`.
"""
