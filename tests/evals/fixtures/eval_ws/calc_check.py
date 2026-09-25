from calc import add  # type: ignore[import-not-found]  # sibling fixture, on sys.path when run as a script

print(f"EVAL_SHELL_OK {add(40, 2)}")
