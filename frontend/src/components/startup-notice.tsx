"use client";

import { useState, useSyncExternalStore } from "react";
import { Clock, FileSearch, Zap } from "lucide-react";
import { Dialog } from "radix-ui";
import { Button } from "@/components/ui/button";

const STORAGE_KEY = "startup-notice-seen";

const details = [
  { icon: Clock, title: "First question: about a minute", text: "Sometimes a few minutes, while the server starts and loads the AI model." },
  { icon: Zap, title: "Next questions: faster", text: "The server stays awake while you chat, then sleeps again after a quiet period." },
  { icon: FileSearch, title: "Job analysis: no wake-up needed", text: "It uses a separate AI service, but checking each requirement still takes a little while." },
];

const subscribe = () => () => {};

function isUnseen() {
  try {
    return sessionStorage.getItem(STORAGE_KEY) === null;
  } catch {
    return true; // Storage can be blocked; the notice still closes for this page.
  }
}

/** Explains the model's cold start once per browser tab. */
export function StartupNotice() {
  const [dismissed, setDismissed] = useState(false);
  // The server can't read session storage, so the notice opens only in the browser.
  const unseen = useSyncExternalStore(subscribe, isUnseen, () => false);

  function dismiss() {
    setDismissed(true);
    try {
      sessionStorage.setItem(STORAGE_KEY, "1");
    } catch {}
  }

  return (
    <Dialog.Root open={unseen && !dismissed} onOpenChange={(open) => { if (!open) dismiss(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fixed inset-0 z-50 bg-black/40 motion-safe:data-open:animate-in motion-safe:data-open:fade-in-0" />
        <Dialog.Content className="fixed top-1/2 left-1/2 z-50 max-h-[calc(100dvh-2rem)] w-[calc(100%-2rem)] max-w-md -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-2xl border bg-background p-6 text-foreground shadow-xl outline-none motion-safe:data-open:animate-in motion-safe:data-open:fade-in-0 motion-safe:data-open:zoom-in-95 sm:p-8">
          <Dialog.Title className="text-xl font-medium tracking-tight">The first chat answer takes a little longer</Dialog.Title>
          <Dialog.Description className="mt-2 text-sm leading-6 text-muted-foreground">
            The chat AI runs on a server that sleeps when nobody is using it. Your first question wakes it up.
          </Dialog.Description>
          <ul className="mt-6 space-y-4">
            {details.map(({ icon: Icon, title, text }) => (
              <li key={title} className="flex gap-3">
                <span className="flex size-9 shrink-0 items-center justify-center rounded-lg bg-muted"><Icon className="size-4" aria-hidden="true" /></span>
                <div><p className="text-sm font-medium">{title}</p><p className="mt-0.5 text-sm leading-5 text-muted-foreground">{text}</p></div>
              </li>
            ))}
          </ul>
          <p className="mt-6 text-sm leading-6 text-muted-foreground">Please keep this page open while you wait.</p>
          <Dialog.Close asChild><Button className="mt-6 h-10 w-full rounded-xl">Got it</Button></Dialog.Close>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}
