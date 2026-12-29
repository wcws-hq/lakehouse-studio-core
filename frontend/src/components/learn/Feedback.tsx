// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { MessageSquare, ThumbsDown, ThumbsUp } from "lucide-react";
import { useState } from "react";
import { api } from "@/app/lib";
import { Button, Dialog, Field, IconButton, TextArea, cx, toast } from "@/components/shell";

type Target = { page: "learn" | "achievements" } | { page: "course"; course: string } | { page: "lesson"; course: string; lesson: string };

const MAX_MESSAGE = 2000;

const send = (target: Target, rating: "up" | "down" | null, message: string) =>
  api<{ saved: boolean }>("/api/learn/feedback", { method: "POST", body: JSON.stringify({ ...target, rating, message }) });

/** "Send feedback" button that opens a dialog with a free text box. The text is stored by the backend. */
export function SendFeedback({ page }: { page: "learn" | "achievements" }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);

  function close() {
    setOpen(false);
    setText("");
  }

  async function submit() {
    setBusy(true);
    try {
      await send({ page }, null, text);
      toast.success("Thanks. Your feedback was saved");
      close();
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Button variant="ghost" icon={<MessageSquare />} onClick={() => setOpen(true)}>Send feedback</Button>
      {open && (
        <Dialog title="Send feedback" onClose={close} width={480}
          description="Tell us what is missing or confusing. We read every note."
          footer={<><Button onClick={close}>Cancel</Button><Button variant="primary" loading={busy} disabled={text.trim().length === 0} onClick={submit}>Submit</Button></>}>
          <Field label={page === "learn" ? "What would make Learn more useful?" : "What would make Achievements more useful?"}
            hint={<span className="tabular-nums">{text.length} / {MAX_MESSAGE}</span>}>
            <TextArea value={text} onChange={(e) => setText(e.target.value)} rows={5} maxLength={MAX_MESSAGE} />
          </Field>
        </Dialog>
      )}
    </>
  );
}

/** "Was this content helpful?" with a thumbs up and down. The rating is stored by the backend. */
export function Helpful({ target }: { target: { page: "course"; course: string } | { page: "lesson"; course: string; lesson: string } }) {
  const [rating, setRating] = useState<"up" | "down" | null>(null);
  const [busy, setBusy] = useState(false);

  async function rate(value: "up" | "down") {
    setBusy(true);
    try {
      await send(target, value, "");
      setRating(value);
    } catch (e) {
      toast.error(e);
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="flex flex-col items-center gap-2">
      <div className={cx("inline-flex h-11 items-center gap-2 rounded-full border px-5",
        rating === null ? "border-[var(--line)] bg-[var(--surface-1)] text-[var(--muted)]" : "border-[var(--accent-4-line)] bg-[var(--ok-bg)] text-[var(--ok)]")}>
        {rating === null ? (
          <>
            <span>Was this content helpful?</span>
            <IconButton label="Helpful" size="sm" icon={<ThumbsUp />} disabled={busy} onClick={() => rate("up")} />
            <IconButton label="Not helpful" size="sm" icon={<ThumbsDown />} disabled={busy} onClick={() => rate("down")} />
          </>
        ) : (
          <span className="inline-flex items-center gap-2 font-medium" role="status">
            {rating === "up" ? <ThumbsUp size={16} aria-hidden /> : <ThumbsDown size={16} aria-hidden />}Thanks for your feedback.
          </span>
        )}
      </div>
    </div>
  );
}
