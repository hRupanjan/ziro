"use client";

import { useState } from "react";

/** A poster until it is clicked: nothing of the video is requested before that.
    Without JavaScript the link opens the file itself. */
export default function Film() {
  const [playing, setPlaying] = useState(false);

  if (playing) {
    return (
      <video
        className="film-frame"
        src="/ziro-launch.mp4"
        poster="/ziro-launch-poster.jpg"
        aria-label="Ziro launch film"
        controls
        autoPlay
        playsInline
        // The link that had focus is gone, so hand focus to the player.
        ref={(video) => {
          video?.focus();
        }}
      />
    );
  }

  return (
    <a
      className="film-frame film-poster"
      href="/ziro-launch.mp4"
      onClick={(e) => {
        e.preventDefault();
        setPlaying(true);
      }}
    >
      <img src="/ziro-launch-poster.jpg" alt="" width={1920} height={1080} loading="lazy" decoding="async" />
      <span className="film-play">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M7,4l13,8l-13,8z" />
        </svg>
        Play the 44 second film
      </span>
    </a>
  );
}
