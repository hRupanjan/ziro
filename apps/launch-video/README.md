# @ziro/launch-video

The Ziro launch film: 44 seconds, 60 fps, as a 1920x1080 cut and a 1080x1920
cut. It is code. The scenes are the ones on the landing page, imported from
`apps/web/app/scenes`, so a change there shows up in the next render.

```bash
pnpm install
pnpm --filter @ziro/launch-video render --out ../ziro-launch-masters
```

That one command composes the film, renders both cuts, and writes
`ziro-launch.mp4` and `ziro-launch-poster.jpg` into `apps/web/public/`. The
masters go to `--out`, which must be outside the repository. Add `--draft` for a
quick 30 fps look that leaves `apps/web` alone. It needs Node 22 or newer and
FFmpeg.

A frame takes a few hundred milliseconds in each worker, so expect several
minutes per cut. `WORKERS=2` lowers memory use, about 450 MB each; more cores
and memory allow more.

## How it fits together

| File | What it does |
| --- | --- |
| `src/cues.mjs` | The edit: when each shot starts. Picture and sound both read it |
| `src/film.tsx` | The markup of every shot, built around the page's scenes |
| `src/film.ts` | One paused GSAP timeline for the whole film |
| `src/film.css` | Where things sit, per format |
| `src/sound.mjs` | The soundtrack, computed: sine waves and seeded noise |
| `src/bundle.mjs` | Turns the page's React scenes into plain HTML and copies the fonts |
| `compose.mjs` | Writes a HyperFrames project per format into `build/` |
| `render.mjs` | Composes, renders, encodes the web version. `--only portrait` does one cut |
| `og.mjs` | Writes the page's Open Graph image, `apps/web/public/og.png` |

Every frame depends only on its time: no clocks, callbacks or random numbers.
Keep it that way, because several workers render different parts at once.

## Tools and licences

- [HyperFrames](https://hyperframes.heygen.com) (Apache-2.0) turns the page into
  frames. `render.mjs` runs a pinned version through `npx` with telemetry off,
  so it never enters the workspace or its lockfile.
- [GSAP](https://gsap.com/standard-license) is free to use here, commercial use
  included, under its standard licence.
- Space Grotesk and JetBrains Mono are under the SIL Open Font License.
- The sound contains no recordings or samples.
