# @ziro/launch-video

The Ziro launch film: 68 seconds, as a 1920x1080 cut and a 1080x1920 cut. It is
code. One hand-drawn ink line tells five everyday pains; each is rewound (the
line un-draws) and the same moment happens again with Ziro in it. Ziro is one
colour, a highlighter under the ink, and appears only where Ziro acts.

```bash
pnpm install
pnpm --filter @ziro/launch-video render --out ../ziro-launch-masters
```

That one command composes the film, renders both cuts, and writes a web version
and a poster of each, `ziro-launch*`, and the spoken lines, `ziro-launch.vtt`,
into `apps/web/public/`. If the length changes, change it in
`apps/web/app/Film.tsx` and in the structured data in `layout.tsx` too. The
masters go to `--out`, which must be outside the repository. Add `--draft` for a
quick, rougher look that leaves `apps/web` alone. It needs Node 22 or newer and
FFmpeg.

`apps/web/public/ziro-demo.gif`, the clip in the README, is not written by that
command. It is 1.35 s to 18.65 s of the landscape cut, 720 wide at 8 pictures a
second; cut it again if the first story changes.

`WORKERS=2` lowers memory use, about 450 MB each; more cores and memory allow
more. `--only portrait` does one cut.

## How it fits together

| File | What it does |
| --- | --- |
| `line/cues.mjs` | The edit: when everything happens, what is said and what is written. Picture and sound both read it |
| `line/stories.mjs` | The six stories, for both formats: what the line, the marker, you and the camera do |
| `line/film.mjs` | Lays the stories out on one sheet; what the picture is at any time |
| `line/you.mjs`, `scenes.mjs`, `hand.mjs` | The character, the things, the handwriting |
| `line/ink.mjs`, `stage.mjs` | The pen, the marker and the paper; captions and end card |
| `line/sound.mjs` | The soundtrack: the one play of the music, which noise goes on which moment, and the mix |
| `line/audio/` | The recordings: voices, one piece of music, eight small noises. Its README says whose they are |
| `line/mouths.mjs` | Measures how loud each spoken line is, for the mouth. Run it after changing a voice |
| `line/decode.mjs` | Reads a recording with FFmpeg |
| `line/main.mjs`, `compose.mjs` | The browser side; writes a HyperFrames project per format into `build/` |
| `line/stills.mjs`, `check.mjs` | Frames without a browser; checks captions, seeking and voices |
| `render.mjs` | Composes, renders, encodes the web version |
| `og.mjs` | Writes the page's Open Graph image, `apps/web/public/og.png` |

The film has to work muted, so the captions carry the meaning and the dialogue
only adds to it. To change a line, replace its file in `line/audio/voices/` and
run `node line/mouths.mjs`; to move it, edit `line/cues.mjs`. The music plays once
without a cut and starts wherever it must for its last chord to land on the last
stroke of the mark, so it follows by itself. The beat is 0.5457 s: change the
length of a story by whole beats and the joins stay on them.

`stills.mjs` and `check.mjs` need `@napi-rs/canvas`, which is not a dependency
here; point `CANVAS` at the `index.js` of a copy.

The film is drawn, so everything in it moves at 12 pictures a second: line,
camera, captions, marker, rewinds and type. `film()` in `line/film.mjs` rounds the
time once, for all of them. The files run at 24 frames a second for the players,
with every picture held for two frames. Do not add motion that runs smoother than
that, and give a camera move enough pictures to be followed.

Every frame depends only on its time: no clocks, callbacks or random numbers.
Keep it that way, because several workers render different parts at once.

## Tools and licences

- [HyperFrames](https://hyperframes.heygen.com) (Apache-2.0) turns the page into
  frames. `render.mjs` runs a pinned version through `npx` with telemetry off,
  so it never enters the workspace or its lockfile.
- [GSAP](https://gsap.com/standard-license) is free to use here, commercial use
  included, under its standard licence.
- Space Grotesk and JetBrains Mono are under the SIL Open Font License.
- The voices are synthetic: HeyGen Voice Turbo on a paid tier, which allows
  commercial use. No person was recorded.
- The music was generated with Google Lyria 4. Google claims no ownership of what
  it generates, and the owner of this project approved the piece.
- The noises are CC0 recordings. `line/audio/README.md` names each source.
