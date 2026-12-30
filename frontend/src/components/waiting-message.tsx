"use client";

import { useEffect, useState } from "react";

const SLOW_REPLY_MS = 10_000;

/** Mount only while waiting. The API doesn't report a cold start, so a slow reply is the cue. */
export function WaitingMessage() {
  const [isSlow, setIsSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setIsSlow(true), SLOW_REPLY_MS);
    return () => clearTimeout(timer);
  }, []);
  return isSlow
    ? "Still working. The model may be waking up, which can take a few minutes after a quiet period."
    : "Waiting for the agent...";
}
