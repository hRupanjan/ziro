// node line/compose.mjs: writes build/line-landscape and build/line-portrait,
// two self-contained HyperFrames projects.
import { build } from "esbuild";
import { cpSync, mkdirSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { copyFonts, FONT_FACES, here, pkg } from "../src/bundle.mjs";
import { DURATION } from "./cues.mjs";
import { synth } from "./sound.mjs";

const { outputFiles } = await build({ entryPoints: [join(here, "line/main.mjs")], bundle: true, format: "iife", target: "es2022", write: false, logLevel: "warning" });
const wav = synth();
for (const [format, w, h] of [["landscape", 1920, 1080], ["portrait", 1080, 1920]]) {
  const dir = join(here, "build", `line-${format}`);
  mkdirSync(dir, { recursive: true });
  copyFonts(dir);
  cpSync(join(pkg("gsap"), "dist/gsap.min.js"), join(dir, "gsap.min.js"));
  writeFileSync(join(dir, "film.js"), outputFiles[0].text);
  writeFileSync(join(dir, "sound.wav"), wav);
  writeFileSync(join(dir, "index.html"), `<!doctype html>
<html lang="en">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=${w}, height=${h}" />
<title>Ziro launch film</title>
<style>
${FONT_FACES}
html, body { margin: 0; background: #f0eadc; }
#root { position: relative; width: ${w}px; height: ${h}px; overflow: hidden; }
#paper { display: block; width: ${w}px; height: ${h}px; }
</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-width="${w}" data-height="${h}" data-duration="${DURATION}">
<canvas id="paper" width="${w}" height="${h}"></canvas>
<audio id="sound" src="sound.wav" data-start="0" data-duration="${DURATION}" data-volume="1"></audio>
</div>
<script src="gsap.min.js"></script>
<script src="film.js"></script>
</body>
</html>
`);
}
console.log(`composed build/line-landscape and build/line-portrait (${DURATION}s)`);
