// pnpm --filter @ziro/launch-video og
// Writes apps/web/public/og.png, 1200x630: the page's hero as one still.
import { spawnSync } from "node:child_process";
import { cpSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { copyFonts, FONT_FACES, here, staticMarkup } from "./src/bundle.mjs";

const dir = join(here, "build/og");
copyFonts(dir);
const gimbal = await staticMarkup('import { Gimbal } from "../web/app/scenes/art"', "<Gimbal />");
const scenes = readFileSync(join(here, "../web/app/scenes/scenes.css"), "utf8");

writeFileSync(join(dir, "index.html"), `<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<title>Ziro</title>
<style>
${FONT_FACES}
${scenes}
:root { --neon: #c4f03c; --neon-dim: #9fd11e; --ink: #0e100f; --ink-raised: #161917; --ink-line: #232725; --bone: #e8eae3; --muted: #8a8f86; --font-grotesk: "Space Grotesk"; --font-mono: "JetBrains Mono"; }
*, *::before, *::after { box-sizing: border-box; }
html, body { width: 100%; height: 100%; }
body { margin: 0; background: #0e100f; color: #e8eae3; font-family: "Space Grotesk", sans-serif; -webkit-font-smoothing: antialiased; }
#root { position: relative; width: 100%; height: 100%; overflow: hidden; background: #0e100f; }
.line { display: block; overflow: hidden; padding-bottom: 0.16em; margin-bottom: -0.16em; white-space: nowrap; }
.inst { position: absolute; aspect-ratio: 640 / 600; left: 630px; top: 40px; width: 584px; }
.gimbal { font-size: 5.84px; }
.g-outer { transform: rotateX(10deg) rotateY(-18deg); }
h1 { position: absolute; left: 64px; top: 158px; margin: 0; font-size: 82px; font-weight: 500; letter-spacing: -0.045em; line-height: 0.98; }
.where { position: absolute; left: 68px; top: 456px; font-size: 30px; color: #a9aea5; }
</style>
</head>
<body>
<div id="root" data-composition-id="og" data-start="0" data-width="1200" data-height="630" data-duration="1">
<h1><span class="line">An agent</span><span class="line">team that</span><span class="line">answers to you.</span></h1>
<p class="where">ziro-agent.com</p>
<div class="inst">${gimbal}</div>
</div>
</body>
</html>
`);
mkdirSync(join(dir, "out"), { recursive: true });
const r = spawnSync(`npx -y hyperframes@0.10.74 render "${dir}" --format png-sequence --fps 1 --output "${join(dir, "out")}" --workers 1 --quiet`, {
  stdio: "inherit",
  shell: true,
  env: { ...process.env, HYPERFRAMES_NO_TELEMETRY: "1" },
});
if (r.status !== 0) process.exit(r.status ?? 1);
cpSync(join(dir, "out/frame_000001.png"), join(here, "../web/public/og.png"));
