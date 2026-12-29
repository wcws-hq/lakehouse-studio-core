// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import ResetPassword from "@/components/auth/pages/ResetPassword";

/** The token is a secret in the URL: keep it out of referrers and search indexes. */
export const metadata = { title: "Choose a new password | Lakehouse Studio", referrer: "no-referrer" as const, robots: { index: false, follow: false } };

export default async function ResetPasswordPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return <ResetPassword token={token} />;
}
