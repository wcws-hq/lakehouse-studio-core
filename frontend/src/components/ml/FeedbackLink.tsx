// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { useState } from "react";
import { MessageCircle } from "lucide-react";
import { api } from "@/app/lib";
import { toast } from "@/components/shell";
import { Btn, Modal, cx, inputCls, linkCls } from "./ui";

/** "Send feedback" link for page titles. Opens a dialog and records the text in the audit log through /api/ml-feedback. */
export function FeedbackLink({ area, label = "Send feedback" }: { area: string; label?: string }) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);

  function close() { setOpen(false); setText(""); }
  async function send() {
    setBusy(true);
    try {
      await api("/api/ml-feedback", { method: "POST", body: JSON.stringify({ area, text: text.trim() }) });
      toast.success("Feedback sent");
      close();
    } catch (e) { toast.error(e); } finally { setBusy(false); }
  }

  return (
    <>
      <button type="button" onClick={() => setOpen(true)} className={cx("inline-flex items-center gap-1.5 text-[13px] font-normal", linkCls)}>
        <MessageCircle size={14} />{label}
      </button>
      {open && (
        <Modal title="Send feedback" onClose={close} width={480}
          footer={<><Btn onClick={close} disabled={busy}>Cancel</Btn><Btn variant="primary" onClick={send} disabled={busy || !text.trim()}>{busy ? "Sending..." : "Send"}</Btn></>}>
          <label className="block">
            <span className="mb-1 block font-medium">What would you like to tell us about {area}?</span>
            <textarea autoFocus className={cx(inputCls, "h-32 w-full resize-y py-2")} value={text} onChange={(e) => setText(e.target.value)} maxLength={4000} />
          </label>
        </Modal>
      )}
    </>
  );
}
