// The edit: when everything happens. Picture, captions, voices and sound all
// read this file. Seconds.
import mouths from "./mouths.json" with { type: "json" };

/** New pictures a second, for everything there is to see: the film is drawn on paper. */
export const DRAWINGS = 12;
/** The time of the picture that is up at `t`. */
export const onGrid = (t) => Math.floor(t * DRAWINGS + 1e-6) / DRAWINGS;

/** A story is told, rewound to `back`, and told again. The voices set the pace;
 * every join, a new story or the end of a rewind, is on a beat of the music. */
const TELL = [
  { name: "files", pain: 9.7, rewind: 0.76, back: 3.5, ziro: 8.73 },
  { name: "allow", pain: 8.25, rewind: 0.47, back: 0.6, ziro: 6.01 },
  { name: "days", pain: 6.75, rewind: 0.89, back: 2.5, ziro: 3.81 },
  { name: "road", pain: 3.43, rewind: 0.4, back: 0.6, ziro: 2.72 },
  { name: "plug", pain: 4.44, rewind: 0.47, back: 0.8, ziro: 3.28 },
  { name: "end", pain: 0, rewind: 0, back: 0, ziro: 7.48 },
];
/** This long before a story is over, the line and the camera are already on
 * their way to the next one. */
export const LEAD = 0.5;
let clock = 0;
export const STORY = Object.fromEntries(TELL.map((s) => {
  const from = clock, turn = from + s.pain, again = turn + s.rewind;
  clock = again + s.ziro;
  return [s.name, { ...s, from, turn, again, to: clock }];
}));
export const DURATION = Math.round(clock * 10) / 10;
const { files, allow, days, road, plug, end } = STORY;

/* ---------- inside the stories: seconds on the clock of that telling ---------- */

export const FILES = {
  pen: [[0, "clock", 0.62], [0.34, "hands", 0], [0.6, "drop", 0], [0.82, "you", 0], [1.4, "table", 0], [1.55, "folder", 0], [1.8, "file0", 0], [2.15, "ask", 0]],
  wave: 1.6, leave: 2.35, gone: 3.05, // out of the picture
  twitch: 3.55,
  pull: [3.75, 4.05, 4.3, 4.5, 4.67], // a minute each, a file each
  knot: 5.0, back: 4.6, stop: 5.35,
  see: 5.7, take: 5.86, pour: 6.1, us: 6.5, where: 6.95,
};
export const FILES2 = {
  twitch: 0.04, mark: 0.18, write: [0.75, 2.8], line: 0.9,
  ticks: [0.1, 0.2, 0.3, 0.4, 0.5], back: 0.3, stop: 0.92,
  ask: 0.9, look: 1.1, sip: 3.16, tempting: 3.72, no: 5.24, keep: 6.88, tick: 7.4,
};
// Seven of them and a sigh are one recording; the eighth comes from the floor.
export const ALLOW = { run: 0.36, yes: [0.39, 1.15, 2.16, 3.1, 3.96, 4.73, 5.41, 6.82], sigh: 6.22, fall: 6.48, last: 6.82, whatever: 7.45, full: 8.05 };
export const ALLOW2 = { session: 0.03, write: [0.06, 1.7], tick: 1.85, on: 2.36, run: 2.3, brake: 3.37, sign: 3.92, hold: 3.94 };
export const DAYS = { sun: [0.22, 2.68, 4.42], at: [0.52, 2.9, 4.66], fall: [2.55, 4.3], cat: 4.9, meow: 6.3 };
export const DAYS2 = { keep: 0.05, go: 0.3, notes: [0.5, 1.2], sun: 1.2, you: 1.42, say: 1.5, shut: 2.6 };
export const ROAD = { you: 0.42, turn: 0.78, no: 0.8, grab: 2.2, left: 2.72, edge: 2.62, stop: 3.3 };
export const ROAD2 = { point: 0.08, say: 0.16, go: 1.0, there: 1.95 };
export const PLUG = { cable: 0.35, you: 0.62, words: 0.95, tags: [0.95, 1.3, 1.65], much: 1.8, dry: [2.5, 3.05], hello: 3.65 };
export const PLUG2 = { next: 0.02, pull: 0.62, dock: 1.0, saying: 1.2, words: [1.35, 2.6], line: 2.62 };
export const END = { wave: 0.3, back: 0.35, ten: 1.5, stay: 2.2, dive: [3.6, 4.6], curl: [3.9, 5.03], fill: 5.03, type: 4.7 };

/* ---------- what is said ---------- */

// The recordings are audio/voices/<file>.ogg; audio/README.md says whose they are.
const you = (at, file, say, more) => ({ who: "you", at, file, say, gain: 1, wet: 0, ...more });
const ziro = (at, file, say, more) => ({ who: "ziro", at, file, say, gain: 1, wet: 0, ...more });
export const LINES = [
  you(files.from + 1.4, "back", "Back in five!"),
  you(files.from + FILES.where, "where", "Um, where did everything go?"),
  ziro(files.again + FILES2.ask, "can-i-delete", "Can I delete your to-do list?"),
  you(files.again + FILES2.tempting, "no-keep", "Tempting... but no, keep it!"),
  ziro(files.again + FILES2.keep, "it-stays", "Okay, it stays!"),
  you(allow.from + ALLOW.run, "yes-run", "Yes! Yes. Yes. Yes. Yes! Yes! Yes! (sighs)"),
  you(allow.from + ALLOW.last, "yes-last", "Yes.", { gain: 0.8 }),
  you(allow.from + ALLOW.whatever, "whatever", "Whatever...", { gain: 0.8 }),
  you(allow.again + ALLOW2.session, "session", "Yes, for the whole session!"),
  ziro(allow.again + ALLOW2.on, "on-it", "I'm on it!"),
  ziro(allow.again + ALLOW2.hold, "hold-on", "Hold on. That's your call."),
  you(days.from + DAYS.at[0], "project-1", "So, the project is..."),
  you(days.from + DAYS.at[1], "project-2", "So, the project..."),
  you(days.from + DAYS.at[2], "project-3", "So, um...", { gain: 0.85 }),
  ziro(days.again + DAYS2.say, "notes", "Morning! I took notes."),
  you(road.from + ROAD.no, "no-no", "No, no, no, left!"),
  you(road.from + ROAD.left, "left", "LEFT!", { gain: 1.12 }),
  you(road.again + ROAD2.say, "left-here", "Left here."),
  ziro(road.again + ROAD2.go, "turning", "Turning!"),
  you(plug.from + PLUG.much, "how-much", "How much?!"),
  you(plug.from + PLUG.hello, "hello", "...hello?", { gain: 0.6, wet: 0.5 }),
  you(plug.again + PLUG2.next, "next", "Next one, please!"),
  ziro(plug.again + PLUG2.saying, "saying", "You were saying?"),
  you(end.again + END.back, "back-again", "Back in five!"),
  ziro(end.again + END.ten, "ten", "Take ten."),
];
export const lasts = (file) => mouths[file].length / 48;

/** How loud `who` is during the drawing at `t`, 0 to 1. */
export const loud = (t, who = "you") => {
  let top = 0;
  for (const l of LINES) {
    if (l.who !== who || t + 1 / DRAWINGS < l.at || t > l.at + lasts(l.file)) continue;
    const i = Math.floor((t - l.at) * 48);
    for (let k = Math.max(0, i); k < i + 48 / DRAWINGS; k++) top = Math.max(top, (mouths[l.file][k] ?? 0) / 100);
  }
  return top;
};
/** How far into a line we are, by breath rather than by clock: 0 to 1. */
export const spoken = (t, file) => {
  const l = LINES.find((q) => q.file === file), m = mouths[file];
  const n = Math.max(0, Math.min(m.length, (t - l.at) * 48));
  let run = 0, all = 0;
  m.forEach((v, i) => { all += v; if (i < n) run += v * Math.min(1, n - i); });
  return run / all;
};

/* ---------- what is written: the film has to work muted ---------- */

export const SAY = [
  { say: "You step away|for five minutes.", from: files.from + 2.45, to: files.from + FILES.take },
  { say: "Your agent deletes|your files.", from: files.from + FILES.pour + 0.1, to: files.turn },
  { say: "Ziro asks|first.", from: files.again + FILES2.line, to: files.again + FILES2.no },
  { say: "You say no.|It stays.", from: files.again + FILES2.no, to: files.to - LEAD },
  { say: "So you|babysit it.", from: allow.from + 1.1, to: allow.turn },
  { say: "You answer|once.", from: allow.again + ALLOW2.write[0], to: allow.again + ALLOW2.brake + 0.3 },
  { say: "This one|still asks.", from: allow.again + ALLOW2.sign, to: allow.to - LEAD },
  { say: "Every morning,|you explain it again.", from: days.from + DAYS.at[0], to: days.turn },
  { say: "Ziro|remembers.", from: days.again + 1.3, to: days.to - LEAD },
  { say: "It goes|the wrong way.", from: road.from + ROAD.turn, to: road.turn },
  { say: "You steer it|mid-task.", from: road.again + ROAD2.say, to: road.to - LEAD },
  { say: "You're stuck with|one model.", from: plug.from + PLUG.you, to: plug.turn },
  { say: "You switch models|and keep talking.", from: plug.again + PLUG2.next, to: plug.to - LEAD },
  { say: "You leave it|running.", from: end.again + END.back, to: end.again + END.stay },
  { say: "You stay in|charge.", from: end.again + END.stay, to: end.again + END.dive[0] },
];
