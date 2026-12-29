// Copyright (c) 2026 Sohaib Khan. All rights reserved.
// SPDX-License-Identifier: Apache-2.0

/**
 * Every keyboard shortcut the app really handles, grouped by area. The cheat sheet dialog, the notebook and flow editor shortcut
 * dialogs render from this list, so there is one place to correct a binding.
 *
 * Each entry cites the file under frontend/src whose code handles the keys (`source`) and a literal piece of that code (`evidence`).
 * `backend/scripts/smoke.py` (check `shortcuts`) fails when the evidence is not found in the source, so a rebound or removed key
 * cannot stay listed. Keep one entry per line and double quoted strings: the check reads this file with a regular expression.
 *
 * Key syntax: `+` joins the keys of one chord, a space separates the steps of a sequence ("D D"). Tokens: Mod (Cmd on macOS, Ctrl
 * elsewhere), Alt (Option on macOS), Shift, Ctrl, WinCtrl (Monaco's KeyMod.WinCtrl: Ctrl on macOS, the Windows key elsewhere), and key names.
 */

export type Shortcut = {
  /** Alternatives that do the same thing. */
  keys: string[];
  label: string;
  source: string;
  evidence: string;
};
type ShortcutGroup = { id: string; title: string; note?: string; shortcuts: Shortcut[] };

export const SHORTCUT_GROUPS: ShortcutGroup[] = [
  { id: "global", title: "Everywhere", shortcuts: [
    { keys: ["?"], label: "Open this list (when no text field is focused)", source: "components/help/ShortcutsHost.tsx", evidence: "e.key === \"?\"" },
    { keys: ["Mod+/"], label: "Open this list (not inside a code editor, where it comments a line)", source: "components/help/ShortcutsHost.tsx", evidence: "e.key === \"/\"" },
    { keys: ["Mod+P"], label: "Focus the search box in the top bar", source: "components/shell/GlobalSearch.tsx", evidence: "e.key.toLowerCase() === \"p\"" },
    { keys: ["Alt+T"], label: "Move focus to the notification toasts", source: "components/shell/Toaster.tsx", evidence: "e.code === \"KeyT\"" },
  ] },
  { id: "search", title: "Top bar search", shortcuts: [
    { keys: ["Down", "Up"], label: "Move through the results", source: "components/shell/GlobalSearch.tsx", evidence: "e.key === \"ArrowDown\"" },
    { keys: ["Enter"], label: "Open the highlighted result, or the full results page", source: "components/shell/GlobalSearch.tsx", evidence: "if (cursor >= 0 && list[cursor] && !newTab) openHit(list[cursor])" },
    { keys: ["Mod+Enter"], label: "Open the full results page in a new tab", source: "components/shell/GlobalSearch.tsx", evidence: "const newTab = e.metaKey || e.ctrlKey" },
    { keys: ["Esc"], label: "Close the results", source: "components/shell/GlobalSearch.tsx", evidence: "if (e.key === \"Escape\") { setOpen(false)" },
  ] },
  { id: "lists", title: "Lists with a filter box", note: "Not while you are typing in a field.", shortcuts: [
    { keys: ["/"], label: "Jobs: jump to the filter box", source: "components/jobs/JobsList.tsx", evidence: "e.key !== \"/\"" },
    { keys: ["/"], label: "Job runs: jump to the Run ID filter", source: "components/jobs/RunsList.tsx", evidence: "e.key !== \"/\"" },
    { keys: ["/"], label: "Recents: jump to the search box", source: "components/home/RecentsView.tsx", evidence: "e.key !== \"/\"" },
    { keys: ["/"], label: "Help center: jump to the search box", source: "components/help/HelpShell.tsx", evidence: "e.key !== \"/\"" },
  ] },
  { id: "dialogs", title: "Dialogs and menus", shortcuts: [
    { keys: ["Esc"], label: "Close the open dialog or popover", source: "components/shell/Dialog.tsx", evidence: "e.key === \"Escape\"" },
    { keys: ["Tab", "Shift+Tab"], label: "Move focus inside a dialog (it wraps around)", source: "components/shell/Dialog.tsx", evidence: "e.key === \"Tab\"" },
    { keys: ["Down", "Up"], label: "Move through the items of a menu", source: "components/shell/Menu.tsx", evidence: "e.key === \"ArrowDown\"" },
    { keys: ["Right", "Left"], label: "Open or close a submenu", source: "components/shell/Menu.tsx", evidence: "e.key === \"ArrowRight\" && hasSub" },
    { keys: ["Down", "Up", "Enter"], label: "Move through and choose an option of a drop-down", source: "components/shell/Select.tsx", evidence: "e.key === \"ArrowDown\"" },
  ] },
  { id: "sql", title: "SQL editor", note: "The editor also has the usual Monaco keys (undo, redo, comment a line, replace). Browsers keep a few keys for themselves (closing a tab, reopening one); if the browser takes them, use the tab's own buttons.", shortcuts: [
    { keys: ["Mod+Enter"], label: "Run the selection, the statement at the cursor, or all (as the Run button is set)", source: "components/sql/MonacoEditor.tsx", evidence: "bind(\"ls.run\", \"Run query\", [m.KeyMod.CtrlCmd | m.KeyCode.Enter]" },
    { keys: ["Mod+S"], label: "Save the query", source: "components/sql/MonacoEditor.tsx", evidence: "bind(\"ls.save\", \"Save query\", [m.KeyMod.CtrlCmd | m.KeyCode.KeyS]" },
    { keys: ["Mod+Shift+F"], label: "Format the query", source: "components/sql/MonacoEditor.tsx", evidence: "bind(\"ls.format\", \"Format query\", [m.KeyMod.CtrlCmd | m.KeyMod.Shift | m.KeyCode.KeyF]" },
    { keys: ["Mod+I"], label: "Generate or edit SQL with Vyx, inline", source: "components/sql/MonacoEditor.tsx", evidence: "bind(\"ls.generate\", \"Generate with AI\", [m.KeyMod.CtrlCmd | m.KeyCode.KeyI]" },
    { keys: ["Mod+Shift+P"], label: "Search editor actions", source: "components/sql/MonacoEditor.tsx", evidence: "bind(\"ls.actions\", \"Search actions\", [m.KeyMod.CtrlCmd | m.KeyMod.Shift | m.KeyCode.KeyP]" },
    { keys: ["Mod+F"], label: "Find in the query", source: "components/sql/QueryPane.tsx", evidence: "trigger(\"actions.find\")" },
    { keys: ["Mod+W"], label: "Close the active editor tab", source: "components/sql/SqlEditor.tsx", evidence: "e.code === \"KeyW\"" },
    { keys: ["Mod+Shift+T"], label: "Reopen the last closed editor tab", source: "components/sql/SqlEditor.tsx", evidence: "e.code === \"KeyT\" && e.shiftKey" },
    { keys: ["Mod+K Mod+\\"], label: "Split the active tab to the right", source: "components/sql/SqlEditor.tsx", evidence: "e.code === \"Backslash\"" },
    { keys: ["Enter"], label: "Ask Vyx (inline): send the prompt, then accept the proposal", source: "components/ai/vyx/inline/InlineAssist.tsx", evidence: "e.key === \"Enter\" && !e.shiftKey && p === \"prompt\"" },
    { keys: ["Esc"], label: "Ask Vyx (inline): stop, or close the prompt", source: "components/ai/vyx/inline/InlineAssist.tsx", evidence: "if (e.key === \"Escape\")" },
  ] },
  { id: "grid", title: "Results grid", note: "Click a cell or Tab to the grid first.", shortcuts: [
    { keys: ["Up", "Down", "Left", "Right"], label: "Move the selected cell", source: "components/grid/Viewport.tsx", evidence: "case \"ArrowDown\"" },
    { keys: ["Shift+Up", "Shift+Down", "Shift+Left", "Shift+Right"], label: "Extend the selection", source: "components/grid/Viewport.tsx", evidence: "e.shiftKey ? { ...s, fr, fc }" },
    { keys: ["Mod+Up", "Mod+Down", "Mod+Left", "Mod+Right"], label: "Jump to the edge of the data", source: "components/grid/Viewport.tsx", evidence: "go(sel ? (mod ? count : 1) : 0, 0)" },
    { keys: ["PageUp", "PageDown"], label: "Move a page up or down", source: "components/grid/Viewport.tsx", evidence: "case \"PageDown\"" },
    { keys: ["Home", "End"], label: "First or last column of the row (with Mod: first or last cell)", source: "components/grid/Viewport.tsx", evidence: "case \"Home\"" },
    { keys: ["Enter"], label: "View the full value of a long or structured cell", source: "components/grid/Viewport.tsx", evidence: "openOverlay(\"view\", sel.fr, sel.fc" },
    { keys: ["Mod+A"], label: "Select every cell", source: "components/grid/Viewport.tsx", evidence: "case \"a\": case \"A\": if (mod)" },
    { keys: ["Mod+C"], label: "Copy the selected cells", source: "components/grid/Viewport.tsx", evidence: "case \"c\": case \"C\": if (mod && sel)" },
    { keys: ["Esc"], label: "Clear the selection", source: "components/grid/Viewport.tsx", evidence: "case \"Escape\": if (sel)" },
  ] },
  { id: "vyx", title: "Vyx and Playground chat boxes", shortcuts: [
    { keys: ["Enter"], label: "Vyx panel: send the message", source: "components/ai/vyx/panel/Composer.tsx", evidence: "if (e.key === \"Enter\" && !e.shiftKey) { e.preventDefault(); submit()" },
    { keys: ["Shift+Enter"], label: "Vyx panel: new line", source: "components/ai/vyx/panel/Composer.tsx", evidence: "if (e.key === \"Enter\" && !e.shiftKey) { e.preventDefault(); submit()" },
    { keys: ["Up", "Down"], label: "Vyx panel: walk through your earlier messages", source: "components/ai/vyx/panel/Composer.tsx", evidence: "recall(-1)" },
    { keys: ["Esc"], label: "Vyx panel: close the @ or / suggestions", source: "components/ai/vyx/panel/Composer.tsx", evidence: "setDismissed(text)" },
    { keys: ["Enter"], label: "Space question box: ask", source: "components/ai/vyx/ChatView.tsx", evidence: "e.key === \"Enter\" && !e.shiftKey && !e.nativeEvent.isComposing" },
    { keys: ["Enter"], label: "Playground: send the prompt", source: "components/ai/playground/Composer.tsx", evidence: "if (e.key === \"Enter\" && !e.shiftKey && !e.nativeEvent.isComposing)" },
    { keys: ["Esc"], label: "Playground: stop the answer while it streams", source: "components/ai/playground/Composer.tsx", evidence: "e.key === \"Escape\" && streaming" },
    { keys: ["Mod+Enter"], label: "Playground: save the system prompt", source: "components/ai/playground/Composer.tsx", evidence: "e.key === \"Enter\" && (e.metaKey || e.ctrlKey)" },
  ] },
  { id: "notebook", title: "Notebook", note: "Command mode is active when a cell is selected but you are not typing in it. Press Esc in a cell to get there and Enter to edit.", shortcuts: [
    { keys: ["Shift+Enter"], label: "Run the cell and select the next one", source: "components/workspace/notebook/CellEditor.tsx", evidence: "bind(\"runAndNext\", \"Run cell and select next\", M.Shift | K.Enter" },
    { keys: ["Mod+Enter"], label: "Run the cell (command mode: every selected cell)", source: "components/workspace/notebook/CellEditor.tsx", evidence: "bind(\"run\", \"Run cell\", M.CtrlCmd | K.Enter" },
    { keys: ["Alt+Enter"], label: "Run the cell and insert one below", source: "components/workspace/notebook/CellEditor.tsx", evidence: "bind(\"runAndInsert\", \"Run cell and insert below\", M.Alt | K.Enter" },
    { keys: ["Alt+Shift+Up", "Alt+Shift+Down"], label: "Run all cells above or below (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "allIds.slice(0, i)" },
    { keys: ["Esc"], label: "Leave edit mode (go to command mode)", source: "components/workspace/notebook/CellEditor.tsx", evidence: "bind(\"exit\", \"Leave edit mode\", K.Escape" },
    { keys: ["Enter"], label: "Edit the selected cell (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "nb.focusCell(cellId)" },
    { keys: ["Up", "K"], label: "Select the previous cell (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "k === \"arrowup\" || k === \"k\"" },
    { keys: ["Down", "J"], label: "Select the next cell (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "k === \"arrowdown\" || k === \"j\"" },
    { keys: ["Shift+Up", "Shift+Down"], label: "Extend the cell selection (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "e.shiftKey && !e.altKey && (k === \"arrowup\" || k === \"arrowdown\")" },
    { keys: ["Mod+A"], label: "Select every cell (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "nb.setSelected(new Set(allIds))" },
    { keys: ["A"], label: "Insert a cell above (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "if (k === \"a\") { stop(); insertAt(i)" },
    { keys: ["B"], label: "Insert a cell below (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "if (k === \"b\") { stop(); insertAt(i + 1)" },
    { keys: ["WinCtrl+Alt+N"], label: "Insert a cell below (while editing)", source: "components/workspace/notebook/CellEditor.tsx", evidence: "M.WinCtrl | M.Alt | K.KeyN" },
    { keys: ["WinCtrl+Alt+P"], label: "Insert a cell above (while editing)", source: "components/workspace/notebook/CellEditor.tsx", evidence: "M.WinCtrl | M.Alt | K.KeyP" },
    { keys: ["D D"], label: "Delete the selected cells (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "if (k === \"d\") nb.removeCells(nb.ids())" },
    { keys: ["I I"], label: "Interrupt the running cell (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "else nb.interrupt()" },
    { keys: ["Ctrl+Alt+Up", "Ctrl+Alt+Down"], label: "Move the selected cells up or down (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "mod && e.ctrlKey && e.altKey && (e.key === \"ArrowUp\" || e.key === \"ArrowDown\")" },
    { keys: ["WinCtrl+Alt+Up", "WinCtrl+Alt+Down"], label: "Move the cell up or down (while editing)", source: "components/workspace/notebook/CellEditor.tsx", evidence: "M.WinCtrl | M.Alt | K.UpArrow" },
    { keys: ["Mod+X"], label: "Cut the selected cells (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "if (k === \"x\") { stop(); nb.copyCells(nb.ids()); nb.removeCells(nb.ids()); }" },
    { keys: ["Mod+C"], label: "Copy the selected cells (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "else if (k === \"c\") { stop(); nb.copyCells(nb.ids()); }" },
    { keys: ["Mod+V"], label: "Paste cells (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "nb.pasteCells()" },
    { keys: ["Mod+Z", "Mod+Shift+Z"], label: "Undo or redo cell changes (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "if (e.shiftKey) nb.redo(); else nb.undo();" },
    { keys: ["Mod+/"], label: "Skip or unskip the selected cells (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "else if (k === \"/\") { stop(); skipSelected(); }" },
    { keys: ["Mod+Shift+F"], label: "Format the SQL cell", source: "components/workspace/notebook/CellEditor.tsx", evidence: "bind(\"format\", \"Format SQL cell\", M.CtrlCmd | M.Shift | K.KeyF" },
    { keys: ["Mod+I"], label: "Generate with Vyx", source: "components/workspace/notebook/CellEditor.tsx", evidence: "bind(\"assist\", \"Generate with Vyx\", M.CtrlCmd | K.KeyI" },
    { keys: ["T"], label: "Edit the cell title (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "input[data-title]" },
    { keys: ["Mod+Shift+E"], label: "Show the cell full screen, or back", source: "components/workspace/notebook/CellView.tsx", evidence: "e.key.toLowerCase() !== \"e\"" },
    { keys: ["Esc"], label: "Leave the full screen cell", source: "components/workspace/notebook/CellView.tsx", evidence: "setFullscreen(false)" },
    { keys: ["Mod+S"], label: "Save the notebook", source: "components/workspace/NotebookEditor.tsx", evidence: "else if (mod && e.key.toLowerCase() === \"s\")" },
    { keys: ["Mod+F"], label: "Find in the notebook", source: "components/workspace/NotebookEditor.tsx", evidence: "e.key.toLowerCase() === \"f\" && !e.shiftKey" },
    { keys: ["Ctrl+Alt+F"], label: "Find and replace", source: "components/workspace/NotebookEditor.tsx", evidence: "e.ctrlKey && e.altKey && e.key.toLowerCase() === \"f\"" },
    { keys: ["Mod+Shift+P"], label: "Search notebook actions", source: "components/workspace/NotebookEditor.tsx", evidence: "mod && e.shiftKey && e.key.toLowerCase() === \"p\"" },
    { keys: ["H"], label: "Show the notebook shortcuts (command mode)", source: "components/workspace/NotebookEditor.tsx", evidence: "if (k === \"h\")" },
  ] },
  { id: "files", title: "File and catalog trees", note: "Focus the list or tree first.", shortcuts: [
    { keys: ["Down", "Up"], label: "Catalog: move through the tree", source: "components/catalog/CatalogTree.tsx", evidence: "e.key === \"ArrowDown\"" },
    { keys: ["Right", "Left"], label: "Catalog: expand or collapse, or step to the child or parent", source: "components/catalog/CatalogTree.tsx", evidence: "e.key === \"ArrowRight\"" },
    { keys: ["Home", "End"], label: "Catalog: first or last row", source: "components/catalog/CatalogTree.tsx", evidence: "e.key === \"Home\"" },
    { keys: ["Enter", "Space"], label: "Catalog: open the object", source: "components/catalog/CatalogTree.tsx", evidence: "e.key === \"Enter\" || e.key === \" \"" },
    { keys: ["Down", "Up", "Right", "Left"], label: "Workspace files: move and expand", source: "components/workspace/BrowserTree.tsx", evidence: "e.key === \"ArrowRight\" || e.key === \"ArrowLeft\"" },
    { keys: ["Enter"], label: "File panel (queries, notebooks): open the item", source: "components/editor/files/FilesPanel.tsx", evidence: "e.key === \"Enter\"" },
    { keys: ["F2"], label: "File panel: rename the item", source: "components/editor/files/FilesPanel.tsx", evidence: "e.key === \"F2\"" },
    { keys: ["Delete"], label: "File panel: move the item to the trash", source: "components/editor/files/FilesPanel.tsx", evidence: "e.key === \"Delete\"" },
    { keys: ["Shift+F10"], label: "File panel: open the item menu", source: "components/editor/files/FilesPanel.tsx", evidence: "e.key === \"F10\" && e.shiftKey" },
  ] },
  { id: "dbt", title: "dbt project", note: "On the Project tab, when no dialog is open.", shortcuts: [
    { keys: ["Mod+Enter"], label: "Run the selected model, seed, snapshot, test or source", source: "app/dbt/page.tsx", evidence: "actions.current.runSelected()" },
    { keys: ["Mod+Shift+Enter"], label: "Build the whole project", source: "app/dbt/page.tsx", evidence: "if (e.shiftKey) void actions.current.start(\"build\")" },
    { keys: ["Down", "Up", "Right", "Left", "Enter"], label: "Move through and open the project tree", source: "app/dbt/_components/Explorer.tsx", evidence: "e.key === \"ArrowRight\" && row?.entry.kind === \"dir\"" },
  ] },
  { id: "prep", title: "Visual data prep", shortcuts: [
    { keys: ["Mod+S"], label: "Save the flow", source: "components/prep/PrepEditor.tsx", evidence: "if (mod && k === \"s\")" },
    { keys: ["Mod+Enter"], label: "Run all Output steps", source: "components/prep/PrepEditor.tsx", evidence: "else if (mod && e.key === \"Enter\")" },
    { keys: ["Mod+Z", "Mod+Shift+Z"], label: "Undo or redo", source: "components/prep/PrepEditor.tsx", evidence: "else if (mod && k === \"z\")" },
    { keys: ["Mod+D"], label: "Duplicate the selected step", source: "components/prep/PrepEditor.tsx", evidence: "else if (mod && k === \"d\")" },
    { keys: ["Delete", "Backspace"], label: "Delete the selected step", source: "components/prep/PrepEditor.tsx", evidence: "(e.key === \"Delete\" || e.key === \"Backspace\") && actions.current.selectedId" },
    { keys: ["Mod+0"], label: "Fit the canvas to the window", source: "components/prep/PrepEditor.tsx", evidence: "else if (mod && e.key === \"0\")" },
    { keys: ["Esc"], label: "Deselect the step", source: "components/prep/PrepEditor.tsx", evidence: "e.key === \"Escape\") setSelectedId(null)" },
  ] },
  { id: "dashboards", title: "Dashboard editor", note: "Not while you are typing in a field.", shortcuts: [
    { keys: ["Mod+Z", "Mod+Shift+Z"], label: "Undo or redo", source: "components/dashboards/DashboardEditor.tsx", evidence: "e.key.toLowerCase() === \"z\" && !typing" },
    { keys: ["Delete", "Backspace"], label: "Delete the selected widget", source: "components/dashboards/DashboardEditor.tsx", evidence: "(e.key === \"Delete\" || e.key === \"Backspace\") && !typing && selectedId" },
    { keys: ["Esc"], label: "Deselect the widget", source: "components/dashboards/DashboardEditor.tsx", evidence: "e.key === \"Escape\" && !typing" },
  ] },
  { id: "docintel", title: "Document Intelligence", note: "Not while you are typing in a field. Viewer and review keys work once the page has focus.", shortcuts: [
    { keys: ["/"], label: "Documents: jump to the search box", source: "components/docintel/documents/DocumentsInbox.tsx", evidence: "e.key !== \"/\"" },
    { keys: ["["], label: "Document viewer: previous page", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"[\":" },
    { keys: ["]"], label: "Document viewer: next page", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"]\":" },
    { keys: ["K"], label: "Document viewer: previous page", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"k\":" },
    { keys: ["J"], label: "Document viewer: next page", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"j\":" },
    { keys: ["PageUp"], label: "Document viewer: previous page", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"PageUp\":" },
    { keys: ["PageDown"], label: "Document viewer: next page", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"PageDown\":" },
    { keys: ["+"], label: "Document viewer: zoom in", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"+\":" },
    { keys: ["-"], label: "Document viewer: zoom out", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"-\":" },
    { keys: ["0"], label: "Document viewer: fit the page width", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"0\":" },
    { keys: ["F"], label: "Document viewer: show or hide the extracted field boxes", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"f\":" },
    { keys: ["B"], label: "Document viewer: show or hide the text block boxes", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"b\":" },
    { keys: ["T"], label: "Document viewer: show or hide the table boxes", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"t\":" },
    { keys: ["G"], label: "Document viewer: show or hide the figure boxes", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"g\":" },
    { keys: ["N"], label: "Document viewer: select the next field", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"n\":" },
    { keys: ["P"], label: "Document viewer: select the previous field", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"p\":" },
    { keys: ["E"], label: "Document viewer: edit the selected field", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"e\":" },
    { keys: ["Esc"], label: "Document viewer: clear the selection", source: "components/docintel/viewer/useViewerKeys.ts", evidence: "case \"Escape\":" },
    { keys: ["A"], label: "Review mode: accept the proposal", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"a\"" },
    { keys: ["Enter", "Mod+Enter"], label: "Review mode: submit the corrections", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"Enter\"" },
    { keys: ["R"], label: "Review mode: reject with a reason", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"r\"" },
    { keys: ["E"], label: "Review mode: escalate", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"e\"" },
    { keys: ["S"], label: "Review mode: skip to the next item without an action", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"s\"" },
    { keys: ["C"], label: "Review mode: claim the item", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"c\"" },
    { keys: ["J", "]"], label: "Review mode: next item", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"j\"" },
    { keys: ["K", "["], label: "Review mode: previous item", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"k\"" },
    { keys: ["N"], label: "Review mode: next field", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"n\"" },
    { keys: ["P"], label: "Review mode: previous field", source: "components/docintel/review/ReviewMode.tsx", evidence: "key === \"p\"" },
    { keys: ["Alt+Up", "Alt+Down"], label: "Schema editor: move the focused field up or down", source: "components/docintel/schemas/FieldTree.tsx", evidence: "e.altKey && (e.key === \"ArrowUp\"" },
    { keys: ["Delete"], label: "Schema editor: delete the focused field", source: "components/docintel/schemas/FieldTree.tsx", evidence: "e.key === \"Delete\"" },
    { keys: ["Alt+Up", "Alt+Down"], label: "Policy editor: move the rule up or down (on its grip)", source: "components/docintel/policies/RuleCard.tsx", evidence: "e.altKey && e.key === \"ArrowUp\"" },
    { keys: ["Down", "Up"], label: "Taxonomy editor: move through the labels", source: "components/docintel/taxonomies/LabelTree.tsx", evidence: "e.key === \"ArrowDown\"" },
    { keys: ["Home", "End"], label: "Taxonomy editor: first or last label", source: "components/docintel/taxonomies/LabelTree.tsx", evidence: "e.key === \"Home\"" },
    { keys: ["F2"], label: "Taxonomy editor: rename the label", source: "components/docintel/taxonomies/LabelTree.tsx", evidence: "e.key === \"F2\"" },
    { keys: ["Delete"], label: "Taxonomy editor: delete the label", source: "components/docintel/taxonomies/LabelTree.tsx", evidence: "e.key === \"Delete\"" },
    { keys: ["Alt+Up", "Alt+Down"], label: "Taxonomy editor: move the label up or down", source: "components/docintel/taxonomies/LabelTree.tsx", evidence: "e.altKey && e.key === \"ArrowUp\"" },
    { keys: ["Alt+Right", "Alt+Left"], label: "Taxonomy editor: move the label into or out of a group", source: "components/docintel/taxonomies/LabelTree.tsx", evidence: "e.altKey && e.key === \"ArrowRight\"" },
  ] },
  { id: "other", title: "Other editors and forms", shortcuts: [
    { keys: ["Mod+S"], label: "Hosted app source editor: save the file", source: "components/apps/CodeEditor.tsx", evidence: "editor.addCommand(m.KeyMod.CtrlCmd | m.KeyCode.KeyS" },
    { keys: ["Mod+S"], label: "Git folder file editor: save the file", source: "components/git/MonacoViews.tsx", evidence: "editor.addCommand(m.KeyMod.CtrlCmd | m.KeyCode.KeyS" },
    { keys: ["Mod+Enter"], label: "Data ingestion upload: create the table", source: "components/ingestion/UploadWizard.tsx", evidence: "e.key === \"Enter\" && info && !problem && !saving" },
    { keys: ["Mod+Enter"], label: "Query comments: post the comment", source: "components/sql/RightPanels.tsx", evidence: "e.key === \"Enter\" && (e.metaKey || e.ctrlKey)" },
  ] },
];

const isMac = () => typeof navigator !== "undefined" && /Mac|iPhone|iPad/.test(navigator.platform);

/** Display tokens of one key string for this platform, a sequence as one list per step: "Mod+K Mod+\\" gives [["⌘","K"],["⌘","\\"]]. */
export function keyTokens(keys: string): string[][] {
  const mac = isMac();
  const name: Record<string, string> = {
    Mod: mac ? "⌘" : "Ctrl", Alt: mac ? "Option" : "Alt", WinCtrl: mac ? "Ctrl" : "Win",
    Up: "↑", Down: "↓", Left: "←", Right: "→", Space: "Space",
  };
  return keys.split(" ").map((step) => step.split("+").map((k) => name[k] ?? k));
}
