// Shared helpers: the fonts, for the film and the Open Graph image, and the
// page's React scenes as plain HTML, for the Open Graph image only.
import { build } from "esbuild";
import { cpSync, mkdirSync } from "node:fs";
import { createRequire } from "node:module";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

export const here = join(dirname(fileURLToPath(import.meta.url)), "..");
const require = createRequire(import.meta.url);
export const pkg = (name) => dirname(require.resolve(`${name}/package.json`));

/** Render one JSX expression to static markup. */
export async function staticMarkup(imports, jsx) {
  const { outputFiles } = await build({
    stdin: {
      contents: `import { renderToStaticMarkup } from "react-dom/server"; ${imports}; module.exports = renderToStaticMarkup(${jsx});`,
      resolveDir: here,
      loader: "tsx",
    },
    // The scenes live in apps/web, so pin react to one copy: ours.
    alias: { react: pkg("react"), "react-dom": pkg("react-dom") },
    bundle: true, platform: "node", format: "cjs", jsx: "automatic", write: false, logLevel: "error",
  });
  const module = { exports: "" };
  new Function("module", "exports", "require", outputFiles[0].text)(module, module.exports, require);
  return module.exports;
}

const FONTS = { "Space Grotesk": ["space-grotesk", "300 700"], "JetBrains Mono": ["jetbrains-mono", "100 800"] };

export const FONT_FACES = Object.entries(FONTS)
  .map(([family, [file, weight]]) => `@font-face { font-family: "${family}"; src: url("fonts/${file}.woff2") format("woff2"); font-weight: ${weight}; }`)
  .join("\n");

export function copyFonts(dir) {
  mkdirSync(join(dir, "fonts"), { recursive: true });
  for (const [file] of Object.values(FONTS)) {
    cpSync(require.resolve(`@fontsource-variable/${file}/files/${file}-latin-wght-normal.woff2`), join(dir, `fonts/${file}.woff2`));
  }
}
