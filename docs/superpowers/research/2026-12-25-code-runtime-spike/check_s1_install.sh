#!/bin/sh
# Row S1: wheels only. Installs and runs on this machine; for macOS and Windows it only resolves.
work=$(mktemp -d); bad=0
for py in 3.11 3.14; do
  uv venv -q -p $py "$work/$py" && uv pip install -q -p "$work/$py" --only-binary :all: 'pydantic-monty~=1.7' &&
    "$work/$py/bin/python" -c 'from pydantic_monty import Monty, __version__
with Monty() as p, p.checkout() as s: assert s.feed_run("40 + 2") == 42
print("installed and ran", __version__)' || bad=1
  for os in x86_64-manylinux_2_28 x86_64-manylinux_2_17 aarch64-manylinux_2_28 x86_64-unknown-linux-musl x86_64-apple-darwin aarch64-apple-darwin x86_64-pc-windows-msvc aarch64-pc-windows-msvc; do
    if echo 'pydantic-monty~=1.7' | uv pip compile -q --only-binary :all: --python-version $py --python-platform $os - >/dev/null 2>&1
    then echo "  $py $os: wheels found"; else echo "  $py $os: NO WHEEL"; fi
  done
done
echo "size: $(du -sh "$work/3.14" | cut -f1); left in $work"
[ $bad = 0 ] && echo "S1 PASS (this machine)" || echo "S1 FAIL"
exit $bad
