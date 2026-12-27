// node line/mouths.mjs: measures how loud every spoken line is, 48 times a
// second, so that a mouth can follow it. Writes mouths.json. Needs FFmpeg; run it
// again only when a recording changes.
import { readdirSync, writeFileSync } from "node:fs";
import { decode } from "./decode.mjs";

const RATE = 48;
const out = {};
for (const f of readdirSync(new URL("audio/voices/", import.meta.url))) {
  const [s] = decode(`voices/${f}`), n = 48000 / RATE;
  const rms = Array.from({ length: Math.ceil(s.length / n) }, (_, i) => Math.sqrt(s.subarray(i * n, (i + 1) * n).reduce((a, v) => a + v * v, 0) / n));
  const top = Math.max(...rms);
  out[f.slice(0, -4)] = rms.map((v) => Math.round((v / top) * 100));
}
writeFileSync(new URL("mouths.json", import.meta.url), `{\n${Object.entries(out).map(([k, v]) => `  "${k}": ${JSON.stringify(v)}`).join(",\n")}\n}\n`);
