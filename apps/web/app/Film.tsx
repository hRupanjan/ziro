"use client";

import { useState } from "react";

/** Phones get the upright cut. The same width decides the frame in globals.css. */
const TALL = "(max-width: 599.98px)";

/** A poster until it is clicked: nothing of the video is requested before that.
    Without JavaScript the link opens the file itself. */
export default function Film() {
  const [cut, setCut] = useState("");

  if (cut) {
    return (
      <video
        className="film-frame"
        src={`${cut}.mp4`}
        poster={`${cut}-poster.jpg`}
        aria-label="Ziro launch film"
        controls
        autoPlay
        playsInline
        // The link that had focus is gone, so hand focus to the player.
        ref={(video) => {
          video?.focus();
        }}
      >
        <track kind="captions" src="/ziro-launch.vtt" srcLang="en" label="English" />
      </video>
    );
  }

  return (
    <a
      className="film-frame film-poster"
      href="/ziro-launch.mp4"
      onClick={(e) => {
        e.preventDefault();
        setCut(matchMedia(TALL).matches ? "/ziro-launch-portrait" : "/ziro-launch");
      }}
    >
      <picture>
        <source media={TALL} srcSet="/ziro-launch-portrait-poster.jpg" width={810} height={1440} />
        <img src="/ziro-launch-poster.jpg" alt="" width={1920} height={1080} loading="lazy" decoding="async" />
      </picture>
      <span className="film-play">
        <svg viewBox="0 0 24 24" aria-hidden="true">
          <path d="M7,4l13,8l-13,8z" />
        </svg>
        Play the 68 second film
      </span>
    </a>
  );
}
