// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { BellRing, MessageSquare, Monitor } from "lucide-react";
import { useCallback, useSyncExternalStore } from "react";
import { Section, SettingRow } from "@/components/admin/SettingsShell";
import { Check, Select, Toggle } from "@/components/admin/ui";
import { Button } from "@/components/shell";
import {
  browserNotifications, nativeAvailable, showNative, toast, useToastPrefs,
  type ToastDuration, type ToastPosition, type ToastPrefs,
} from "@/components/shell/toast";
import { saveToastPrefs } from "./toastPrefs";
import type { NotifyEvent } from "./types";

const POSITIONS: { value: ToastPosition; label: string }[] = [
  { value: "bottom-right", label: "Bottom right" },
  { value: "bottom-left", label: "Bottom left" },
  { value: "bottom-center", label: "Bottom center" },
  { value: "top-right", label: "Top right" },
  { value: "top-left", label: "Top left" },
  { value: "top-center", label: "Top center" },
];
const DURATIONS: { value: ToastDuration; label: string }[] = [
  { value: "short", label: "Short (about 3 seconds)" },
  { value: "normal", label: "Normal (about 5 seconds)" },
  { value: "long", label: "Long (about 10 seconds)" },
  { value: "sticky", label: "Until I close them" },
];
const SEVERITIES: { id: keyof ToastPrefs["severities"]; label: string }[] = [
  { id: "success", label: "Success" }, { id: "info", label: "Information" }, { id: "warning", label: "Warnings" }, { id: "error", label: "Errors" },
];

/** Toast look and content. Each change applies at once in this browser and is saved with the user. */
export function ToastSection({ events }: { events: NotifyEvent[] }) {
  const prefs = useToastPrefs();
  const change = (next: ToastPrefs) => { saveToastPrefs(next).catch(() => undefined); };
  const hasEvent = (id: string) => !prefs.mutedEvents.includes(id);

  return (
    <Section title="Toasts" icon={<MessageSquare />} hue="cyan">
      <SettingRow title="Mute all toasts" description="Nothing pops up on screen. The bell in the top bar and your other channels keep working.">
        <Toggle checked={prefs.muted} label="Mute all toasts" onChange={(muted) => change({ ...prefs, muted })} />
      </SettingRow>
      <SettingRow title="Position" description="Where toasts stack on the screen.">
        <Select label="Toast position" value={prefs.position} options={POSITIONS} onChange={(v) => change({ ...prefs, position: v as ToastPosition })} className="w-[200px]" />
      </SettingRow>
      <SettingRow title="How long they stay" description="Applies to success, information and warning toasts. They stay while you hover over them.">
        <Select label="Toast duration" value={prefs.duration} options={DURATIONS} onChange={(v) => change({ ...prefs, duration: v as ToastDuration })} className="w-[220px]" />
      </SettingRow>
      <SettingRow title="Keep errors until dismissed" description="Error toasts stay on screen until you close them, so a failure is never missed.">
        <Toggle checked={prefs.stickyErrors} label="Keep error toasts until dismissed" onChange={(stickyErrors) => change({ ...prefs, stickyErrors })} />
      </SettingRow>
      <SettingRow title="Show toasts for" description="Turn off the kinds of toast you do not want to see.">
        <div className="flex flex-wrap justify-end gap-x-5 gap-y-2">
          {SEVERITIES.map((s) => (
            <Check key={s.id} checked={prefs.severities[s.id]} onChange={(on) => change({ ...prefs, severities: { ...prefs.severities, [s.id]: on } })}>{s.label}</Check>
          ))}
        </div>
      </SettingRow>
      <SettingRow title="Live events" description="Events from the server that pop up the moment they happen. Each one is still kept in the bell when you turn its toast off.">
        <div className="flex max-w-[420px] flex-col gap-2">
          {events.map((e) => (
            <Check key={e.id} checked={hasEvent(e.id)}
              onChange={(on) => change({ ...prefs, mutedEvents: on ? prefs.mutedEvents.filter((x) => x !== e.id) : [...prefs.mutedEvents, e.id] })}>{e.label}</Check>
          ))}
        </div>
      </SettingRow>
    </Section>
  );
}

const subscribeNative = (cb: () => void) => {
  window.addEventListener(browserNotifications.event, cb);
  return () => window.removeEventListener(browserNotifications.event, cb);
};

type Permission = NotificationPermission | "unsupported";

const permissionText: Record<Permission, string> = {
  granted: "Allowed in this browser.",
  default: "Not asked yet. Turning this on asks the browser for permission.",
  denied: "Blocked. Allow notifications for this site in your browser's site settings, then reload this page.",
  unsupported: "This browser or page cannot show system notifications (they need HTTPS or localhost).",
};

/** System notifications from this browser while the tab is in the background. Web Push below covers a closed browser. */
export function BrowserSection() {
  const enabled = useSyncExternalStore(subscribeNative, browserNotifications.enabled, () => false);
  const permission = useSyncExternalStore<Permission>(subscribeNative, () => (nativeAvailable() ? Notification.permission : "unsupported"), () => "unsupported");

  const turnOn = useCallback(async (on: boolean) => {
    if (!on) { browserNotifications.set(false); return; }
    const result = nativeAvailable() && Notification.permission === "default" ? await Notification.requestPermission() : permission;
    if (result === "granted") {
      browserNotifications.set(true);
      toast.success("Browser notifications are on");
    } else {
      browserNotifications.set(false); // also tells the page to re-read the permission
      toast.warning(result === "denied" ? "The browser blocked notifications for this site." : "Notification permission was dismissed. Turn this on again and choose Allow.", { key: "native-permission" });
    }
  }, [permission]);

  const test = () => {
    showNative("Test notification", "This is how a browser notification from Lakehouse Studio looks.", "test", "/settings/user/notifications");
    toast.info("Test notification sent", { description: "A system notification should appear. When this tab is in the background, every toast also shows as one." });
  };

  const usable = permission === "granted";
  return (
    <Section title="Browser notifications" icon={<Monitor />} hue="blue">
      <SettingRow title="Notify me when this tab is in the background" description={<>{permissionText[permission]} {usable && !enabled && "Turn it on to get a system notification for each toast while you are in another tab or app."}</>}>
        <Toggle checked={enabled && usable} label="Browser notifications" disabled={permission === "unsupported" || permission === "denied"} onChange={turnOn} />
      </SettingRow>
      <SettingRow title="Try it" description="Sends one system notification now so you can check that your browser and operating system show it.">
        <Button icon={<BellRing />} disabled={!usable || !enabled} onClick={test}>Send test</Button>
      </SettingRow>
    </Section>
  );
}
