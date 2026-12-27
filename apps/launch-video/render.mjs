// pnpm --filter @ziro/launch-video render [--draft] [--only landscape|portrait] [--out DIR]
//
// Composes the film, renders both cuts with HyperFrames, and writes their web
// versions, posters and spoken lines into apps/web/public. Masters go to --out, which has to
// be outside the repository (default: ../ziro-launch-masters next to it).
import { spawnSync } from "node:child_process";
import { mkdirSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { DRAWINGS, lasts, LINES } from "./line/cues.mjs";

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
// Players like 24 frames a second, so every picture is held for two. The second one is
// told to spend nothing (addroi) and the encoder not to look for anything better
// (refs, subme, mbtree), which makes it a true copy of the first. B-frames would mix neighbours.
const RATE = String(2 * DRAWINGS);
const TWICE = `fps=${RATE},split[a][b];[a]select=not(mod(n\\,2))[a];[b]select=mod(n\\,2),addroi=0:0:iw:ih:1[b];[a][b]interleave`;
const HELD = ["-r", RATE, "-c:v", "libx264", "-preset", "slower", "-bf", "0", "-refs", "1", "-g", "240", "-pix_fmt", "yuv420p"];
const size = (f) => `${(statSync(f).size / 1e6).toFixed(1)} MB  ${f}`;

run("node", [join(here, "line/compose.mjs")]);

const master = (format) => join(out, `ziro-launch-${format}${draft ? "-draft" : ""}.mp4`);
for (const format of only ? [only] : ["landscape", "portrait"]) {
  const raw = join(out, `raw-${format}.mp4`);
  run("npx", ["-y", HYPERFRAMES, "render", join(here, "build", `line-${format}`), "--output", raw, "--fps", String(DRAWINGS), "--quality", draft ? "draft" : "delivery", ...(draft ? [] : ["--crf", "8"]), "--workers", process.env.WORKERS ?? "3", "--quiet"]);
  // HyperFrames turns this mix down by 2.3 dB; put it back as it was made.
  run("ffmpeg", ["-loglevel", "error", "-y", "-i", raw, "-i", join(here, "build", `line-${format}`, "sound.wav"), "-map", "0:v", "-map", "1:a", "-vf", TWICE, ...HELD, "-crf", "17", "-x264-params", "mbtree=0:subme=2", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", master(format)]);
  console.log(size(master(format)));
  if (draft) { rmSync(raw); continue; }
  const web = join(pub, `ziro-launch${format === "portrait" ? "-portrait" : ""}`);
  // Two passes to about 6 MB. The paper's grain is too fine to keep at that size, so
  // some of it goes first, within each picture only; the chroma offset keeps the paper
  // from changing colour.
  const x264 = ["-loglevel", "error", "-y", "-i", raw, "-i", master(format), "-map", "0:v", "-map", "1:a", "-vf", `hqdn3d=2:2:0.1:0.1,${TWICE}`, ...HELD, "-x264-params", "mbtree=0:subme=2:chroma-qp-offset=-6", "-b:v", "570k", "-maxrate", "3M", "-bufsize", "6M", "-passlogfile", join(out, `pass-${format}`)];
  run("ffmpeg", [...x264, "-pass", "1", "-an", "-f", "null", "-"]);
  run("ffmpeg", [...x264, "-pass", "2", "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", `${web}.mp4`]);
  // The wide poster has the play button where the caption would be, so it is from just before the caption.
  run("ffmpeg", ["-loglevel", "error", "-y", "-ss", format === "portrait" ? "8.4" : "6.17", "-i", master(format), "-vf", `scale=${format === "portrait" ? "810:1440:" : ""}in_color_matrix=bt709:out_color_matrix=bt601:out_range=full`, "-frames:v", "1", "-q:v", "4", `${web}-poster.jpg`]);
  rmSync(raw);
  console.log(size(`${web}.mp4`));
  console.log(size(`${web}-poster.jpg`));
}

if (!draft) {
  const at = (t) => new Date(t * 1000).toISOString().slice(11, 23);
  const cues = LINES.map((l) => `${at(l.at)} --> ${at(l.at + lasts(l.file))} line:0\n<v ${l.who === "you" ? "You" : "Ziro"}>${l.say}`);
  writeFileSync(join(pub, "ziro-launch.vtt"), `WEBVTT\n\n${cues.join("\n\n")}\n`);
}
