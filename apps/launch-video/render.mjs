// pnpm --filter @ziro/launch-video render [--draft] [--only landscape|portrait] [--out DIR]
//
// Composes the film, renders both cuts with HyperFrames, and writes the web
// version and its poster into apps/web/public. Masters go to --out, which has to
// be outside the repository (default: ../ziro-launch-masters next to it).
import { spawnSync } from "node:child_process";
import { mkdirSync, statSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const HYPERFRAMES = "hyperframes@0.10.74"; // Apache-2.0; run through npx, never installed in the workspace
const here = dirname(fileURLToPath(import.meta.url));
const args = process.argv.slice(2);
const draft = args.includes("--draft");
const only = args.includes("--only") && args[args.indexOf("--only") + 1];
const repo = resolve(here, "../..");
const out = resolve(args.includes("--out") ? args[args.indexOf("--out") + 1] : join(repo, "../ziro-launch-masters"));
const pub = join(repo, "apps/web/public");
if (out.startsWith(repo + (process.platform === "win32" ? "\\" : "/"))) throw new Error("--out must be outside the repository: masters are too large to commit");
mkdirSync(out, { recursive: true });

const run = (cmd, argv) => {
  const r = spawnSync([cmd, ...argv.map((a) => (/[\s;&|()]/.test(a) ? `"${a}"` : a))].join(" "), {
    stdio: "inherit",
    shell: true,
    env: { ...process.env, HYPERFRAMES_NO_TELEMETRY: "1" },
  });
  if (r.status !== 0) process.exit(r.status ?? 1);
};
const size = (f) => `${(statSync(f).size / 1e6).toFixed(1)} MB  ${f}`;

run("node", [join(here, "compose.mjs")]);

const master = (format) => join(out, `ziro-launch-${format}${draft ? "-draft" : ""}.mp4`);
for (const format of only ? [only] : ["landscape", "portrait"]) {
  run("npx", ["-y", HYPERFRAMES, "render", join(here, "build", format), "--output", master(format), "--fps", draft ? "30" : "60", "--quality", draft ? "draft" : "delivery", "--workers", process.env.WORKERS ?? "3", "--quiet"]);
  console.log(size(master(format)));
}

if (!draft && only !== "portrait") {
  const web = join(pub, "ziro-launch.mp4");
  const poster = join(pub, "ziro-launch-poster.jpg");
  run("ffmpeg", ["-loglevel", "error", "-y", "-i", master("landscape"), "-c:v", "libx264", "-preset", "slow", "-crf", "21", "-maxrate", "3M", "-bufsize", "6M", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", web]);
  run("ffmpeg", ["-loglevel", "error", "-y", "-ss", "6.2", "-i", master("landscape"), "-vf", "scale=in_color_matrix=bt709:out_color_matrix=bt601:out_range=full", "-frames:v", "1", "-q:v", "4", poster]);
  console.log(size(web));
  console.log(size(poster));
}
