// Writes build/landscape and build/portrait: two self-contained HyperFrames
// projects (HTML, one script, fonts, sound) made from the page's own scenes.
import { build } from "esbuild";
import { cpSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join } from "node:path";
import { copyFonts, FONT_FACES, here, pkg, staticMarkup } from "./src/bundle.mjs";
import { DURATION } from "./src/cues.mjs";
import { synth } from "./src/sound.mjs";

const out = join(here, "build");
mkdirSync(out, { recursive: true });

const verdict = '<p class="verdict" role="status"></p>';
const markup = await staticMarkup('import Film from "./src/film.tsx"', "<Film />");
if (!markup.includes(verdict)) throw new Error("the gate's verdict line changed in art.tsx; update compose.mjs");

// Motion. GSAP is loaded as its own file, unmodified, so HyperFrames' check for
// clocks and timers reads our code and not the library's.
const { outputFiles } = await build({
  entryPoints: [join(here, "src/film.ts")],
  bundle: true, format: "iife", target: "es2022", write: false, logLevel: "warning",
  plugins: [{
    name: "gsap-global",
    setup(b) {
      b.onResolve({ filter: /^gsap$/ }, () => ({ path: "gsap", namespace: "global" }));
      b.onLoad({ filter: /.*/, namespace: "global" }, () => ({ contents: "export default window.gsap" }));
    },
  }],
});

// One project per format.
const css = readFileSync(join(here, "../web/app/scenes/scenes.css"), "utf8") + readFileSync(join(here, "src/film.css"), "utf8");
const wav = synth();
for (const [format, w, h] of [["landscape", 1920, 1080], ["portrait", 1080, 1920]]) {
  const dir = join(out, format);
  copyFonts(dir);
  cpSync(join(pkg("gsap"), "dist/gsap.min.js"), join(dir, "gsap.min.js"));
  writeFileSync(join(dir, "film.js"), outputFiles[0].text);
  writeFileSync(join(dir, "sound.wav"), wav);
  writeFileSync(join(dir, "index.html"), `<!doctype html>
<html lang="en" data-format="${format}">
<head>
<meta charset="UTF-8" />
<meta name="viewport" content="width=${w}, height=${h}" />
<title>Ziro launch film</title>
<style>
${FONT_FACES}
${css}
</style>
</head>
<body>
<div id="root" data-composition-id="main" data-start="0" data-width="${w}" data-height="${h}" data-duration="${DURATION}">
${markup
    .replace(verdict, '<p class="verdict">Runs once. The next one waits again.</p>')
    // The allowed label sits exactly over the waiting one, on purpose.
    .replaceAll('class="chip call-', 'data-layout-allow-overlap class="chip call-')}
<audio id="sound" src="sound.wav" data-start="0" data-duration="${DURATION}" data-volume="1"></audio>
</div>
<script src="gsap.min.js"></script>
<script src="film.js"></script>
</body>
</html>
`);
}
console.log(`composed build/landscape and build/portrait (${DURATION}s)`);
