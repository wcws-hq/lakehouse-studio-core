// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import ConfirmEmail from "@/components/auth/pages/ConfirmEmail";

/** The token is a secret in the URL: keep it out of referrers and search indexes. */
export const metadata = { title: "Confirm your email | Lakehouse Studio", referrer: "no-referrer" as const, robots: { index: false, follow: false } };

export default async function ConfirmEmailPage({ params }: { params: Promise<{ token: string }> }) {
  const { token } = await params;
  return <ConfirmEmail token={token} />;
}
