// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

"use client";
import { createContext } from "react";

/** True while the cell below is shown full screen, so its output can use the extra room. */
export const CellFullscreenContext = createContext(false);

/** False when the person may not change this notebook (CAN_RUN or CAN_VIEW): its cells open read-only. */
export const NotebookEditableContext = createContext(true);
