"use client";

import { useEffect, useState } from "react";

const SLOW_REPLY_MS = 10_000;

/** Mount only while waiting. */
export function WaitingMessage() {
  const [isSlow, setIsSlow] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setIsSlow(true), SLOW_REPLY_MS);
    return () => clearTimeout(timer);
  }, []);
  return isSlow
    ? "Still working. This answer is taking a little longer than usual."
    : "Waiting for the agent...";
}
