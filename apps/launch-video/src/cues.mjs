// The edit. Everything lands on a half-second grid (120 bpm), which is what lets
// the picture and the synthesised sound share one list.
export const DURATION = 44;

export const AT = {
  open: 0,
  slam: 3,
  title: 4.5,
  rules: 8,
  gate: 12,
  wall: 17,
  team: 21.5,
  tools: 26,
  steer: 30,
  words: 35.5,
  end: 38.5,
};

/** Seconds into the gate scene at which "allow" is pressed. */
export const PRESS = 2.5;

/** One word every half second. */
export const WORDS = ["Any model", "MCP", "Plugins", "Skills", "Memory", "Headless"];

/** Commands leaving the agent in the opening, one every 0.17 s from 0.3 s. */
export const BURST = { from: 0.3, every: 0.17 };
