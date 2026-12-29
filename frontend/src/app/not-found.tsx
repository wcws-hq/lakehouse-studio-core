// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

import { SearchX } from "lucide-react";
import { Button } from "@/components/shell/Button";
import { StatusPanel } from "@/components/auth/StatusPanel";

export const metadata = { title: "Page not found | Lakehouse Studio" };

export default function NotFound() {
  return (
    <StatusPanel icon={<SearchX size={22} />} code="Error 404" title="Page not found"
      actions={<Button variant="primary" href="/" className="ls-auth-press h-10! rounded-lg! px-5">Go to Home</Button>}>
      This address does not match any page in the workspace. It may have been moved or deleted.
    </StatusPanel>
  );
}
