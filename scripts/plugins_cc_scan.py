import os
"""Count which Claude Code plugin spec features the locally installed CC plugins use.

Evidence for docs/superpowers/plans/2026-10-02-plugins-cc-parity.md. Read-only.
--root <dir> scans another plugins dir (relative installPath values resolve against it),
e.g. tests/fixtures/cc_plugin_corpus. --json prints the counters as sorted JSON.
"""
import argparse, json, re, pathlib, collections
ap = argparse.ArgumentParser()
ap.add_argument("--root", type=pathlib.Path, default=pathlib.Path(os.environ.get("CLAUDE_CONFIG_DIR") or pathlib.Path.home()/".claude")/"plugins")
ap.add_argument("--json", action="store_true")
args = ap.parse_args()
cc = args.root
data = json.loads((cc/"installed_plugins.json").read_text(encoding="utf-8"))["plugins"]
c: collections.Counter[str] = collections.Counter(); ex: dict[str, list[str]] = collections.defaultdict(list)
def hit(k, name): c[k]+=1; ex[k].append(name)
hook_types: collections.Counter[str | None] = collections.Counter(); events: collections.Counter[str] = collections.Counter(); matchers: collections.Counter[str] = collections.Counter()
for key, recs in data.items():
    p = pathlib.Path(recs[0]["installPath"])
    if not p.is_absolute(): p = cc/p
    if not p.is_dir(): continue
    hit("total", key)
    m = {}
    mp = p/".claude-plugin/plugin.json"
    if mp.is_file():
        try: m = json.loads(mp.read_text(encoding="utf-8"))
        except Exception: hit("bad_manifest", key)
    for f in ("commands","agents","skills","hooks","mcpServers","lspServers","outputStyles","userConfig","dependencies","defaultEnabled","settings","channels","experimental","monitors","displayName"):
        if f in m: hit("manifest."+f, key)
    if isinstance(m.get("author"), dict): hit("author_object", key)
    for d in ("bin","output-styles","monitors","themes","workflows"):
        if (p/d).is_dir(): hit("dir."+d, key)
    for f in (".lsp.json","settings.json","SKILL.md"):
        if (p/f).is_file(): hit("file."+f, key)
    if (p/"agents").is_dir() and any(x.is_dir() for x in (p/"agents").iterdir()): hit("nested_agents", key)
    if (p/"commands").is_dir() and any(x.is_dir() for x in (p/"commands").iterdir()): hit("nested_commands", key)
    for md in list(p.glob("skills/*/SKILL.md"))+list(p.glob("agents/**/*.md"))+list(p.glob("commands/**/*.md")):
        t = md.read_text(encoding="utf-8", errors="ignore")
        if "${CLAUDE_PLUGIN_ROOT}" in t: hit("md_plugin_root", key); break
    for md in p.glob("agents/**/*.md"):
        head = md.read_text(encoding="utf-8", errors="ignore")[:1500]
        if re.search(r"^tools:", head, re.M): hit("agent_tools_fm", key); break
    for md in p.glob("agents/**/*.md"):
        head = md.read_text(encoding="utf-8", errors="ignore")[:1500]
        if re.search(r"^model:\s*(sonnet|opus|haiku|inherit)", head, re.M): hit("agent_model_alias", key); break
    for md in p.glob("commands/**/*.md"):
        head = md.read_text(encoding="utf-8", errors="ignore")[:1500]
        if re.search(r"^allowed-tools:", head, re.M): hit("cmd_allowed_tools", key); break
    mcp = p/".mcp.json"
    if mcp.is_file():
        t = mcp.read_text(encoding="utf-8", errors="ignore")
        if "${CLAUDE_PLUGIN_ROOT}" in t: hit("mcp_plugin_root", key)
        if "user_config" in t: hit("mcp_user_config", key)
        try:
            j = json.loads(t)
            if "mcpServers" not in j: hit("mcp_no_wrapper", key)
        except Exception: pass
    hj = p/"hooks/hooks.json"
    if hj.is_file():
        try:
            h = json.loads(hj.read_text(encoding="utf-8"))["hooks"]
            for ev, ents in h.items():
                events[ev]+=1
                for e in ents:
                    matchers[e.get("matcher","*")]+=1
                    for hh in e.get("hooks",[]): hook_types[hh.get("type")]+=1
        except Exception: hit("bad_hooks", key)
if args.json:
    print(json.dumps({"counts": c, "hook_types": {str(k): v for k, v in hook_types.items()},
                      "events": events, "matchers": matchers}, indent=1, sort_keys=True))
    raise SystemExit
for k,v in sorted(c.items()): print(f"{v:3d} {k}  {', '.join(ex[k][:4]) if k!='total' else ''}")
print("hook types", dict(hook_types)); print("events", dict(events)); print("matchers", dict(matchers.most_common(12)))
