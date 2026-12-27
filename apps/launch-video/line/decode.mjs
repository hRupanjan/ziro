// A recording from line/audio as 48 kHz samples: one Float32Array per channel.
import { spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";

const cache = new Map();
export function decode(file, channels = 1) {
  const key = `${file} ${channels}`;
  if (!cache.has(key)) {
    const path = fileURLToPath(new URL(`audio/${file}`, import.meta.url));
    const { stdout, status, stderr } = spawnSync("ffmpeg", ["-v", "error", "-i", path, "-ac", String(channels), "-ar", "48000", "-f", "f32le", "-"], { maxBuffer: 1 << 27 });
    if (status !== 0) throw new Error(`ffmpeg could not read ${path}: ${stderr}`);
    const all = new Float32Array(new Uint8Array(stdout).buffer), n = all.length / channels;
    cache.set(key, Array.from({ length: channels }, (_, c) => (channels === 1 ? all : Float32Array.from({ length: n }, (_, i) => all[i * channels + c]))));
  }
  return cache.get(key);
}
