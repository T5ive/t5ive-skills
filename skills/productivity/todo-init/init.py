#!/usr/bin/env python3
"""todo-init: bootstrap the todo/ task system in a project. Idempotent.

Usage:
    python init.py [project-root] [--jira|--no-jira-support] [--no-jira]
                   [--phases "2,3,4"] [--from legacy-notes-file]

Creates the todo/ skeleton (features/ or phase-N/ folders, bugs/, archive/),
inbox.md with default headers (General, Misc, Phase N), backlog.md, misc.md,
_board.base (starter Obsidian Bases config), optional Jira artifacts and rules,
and appends the Todo workflow rules to AGENTS.md (created if missing, skipped
if the section exists); ensures /todo/.obsidian/ is gitignored. --from seeds
inbox.md with an existing notes file verbatim (its ## headers are preserved;
header-less content lands under ## General). Reports created vs skipped for
every piece.
"""
import argparse
import os
import re
import sys
from pathlib import Path

RULES = """## Todo workflow

Task files live in `todo/` — 1 file = 1 feature/bug/refactor, kebab-case English filename, short title (Thai or English) in the `name` property (no `#` heading needed).

1. Files use `status: open|fin` and `stage: todo|preop|mise|wip|probe|gate` for the dev-side workflow; never mirror Jira's `In Progress`/`Test` statuses into these fields.
2. Set `status: fin` + `done: YYYY-MM-DD` when the user explicitly orders closure. A bare todo-finish invocation means `--done all` for eligible open Gate tasks. The `done` field remains the closing date.
3. Triage creates `stage: todo`. The dev sets `preop` while waiting for short-term information or test results, then `mise` when details are ready. AI leaves `todo` and `preop` alone, sets `wip` when work starts and `probe` when implementation is complete. Only after the dev explicitly confirms their test passed, move `probe` to `gate` (manually or via todo-finish --pass). Treat a dev-set `gate` as that confirmation; preserve it without requiring a separate chat confirmation. Automated tests passing alone do not confirm dev testing. `gate` waits for Tester or final acceptance. A failed dev test or Tester rejection returns `probe`/`gate` to `wip` with the reason in `## Progress`.
4. Never delete or move task files. Archiving happens only via the sweep command.
5. Read the task file before starting work on it. Use its `## Raw`/`## Tasks` and explicit user clarifications as the implementation spec.
6. When starting work, fill `## Related files` if the user left it empty or incomplete; skip if `## Progress` already records the files.
7. At the end of a work session append one line to the task file: `- YYYY-MM-DD: <what happened>` (append only).
8. Customer change requests are `type: feature`: append to the still-open original feature file; create a new file only if the original is fin or archived.
9. When the user requests `recap` for a task with a todo file, append a dated report under `## Before / After` in that task file, preserve previous reports, and reply briefly in chat with a link. An explicit user destination overrides this rule. This sets the destination only; it does not invoke recap automatically or change task status.
"""

JIRA_RULES = """
### Jira

Use Jira only at Gate/closure to check whether acceptance passed or failed; Jira does not define task details. Add `jira: JIRA:KEY-123` only when the task has a Jira ticket; otherwise omit the property. When Jira reaches Done, set `status: fin` + `done: YYYY-MM-DD`. An explicit todo-finish closure also closes eligible Gate tasks regardless of Jira status and does not change Jira.
"""

INBOX_INTRO = """# Inbox

"""

BACKLOG = """# Backlog

Wait / low priority
"""

MISC = """# Misc

Misc / questions / remarks
"""

def view_layout(with_phase: bool, closing: bool = False, with_jira: bool = True) -> str:
    """Shared columns, sort, and widths for every board view."""
    phase_col = "      - phase\n" if with_phase else ""
    closing_cols = "      - status\n      - done\n" if closing else ""
    jira_col = "      - jira\n" if with_jira else ""
    return (
        "    order:\n"
        "      - name\n"
        "      - stage\n"
        + closing_cols
        + "      - type\n"
        + phase_col
        + "      - formula.created_display\n"
        + jira_col
        + "      - file.name\n"
        + "    sort:\n"
        + "      - property: created\n"
        + "        direction: ASC\n"
        + "      - property: type\n"
        + "        direction: ASC\n"
        + "      - property: name\n"
        + "        direction: ASC\n"
        + "    columnSize:\n"
        + "      note.type: 94\n"
        + "      file.name: 120\n"
    )


def stage_view(name: str, stage: str, with_phase: bool, with_jira: bool) -> str:
    """One table view pinned to a single stage."""
    return (
        "  - type: table\n"
        f"    name: {name}\n"
        "    filters:\n"
        "      and:\n"
        f'        - stage == "{stage}"\n'
        + view_layout(with_phase, closing=stage == "gate", with_jira=with_jira)
    )


def board_yaml(with_phase: bool, with_jira: bool = True) -> str:
    """Build the _board.base content. No placeholders — the returned string is final."""
    return (
        "filters:\n"
        "  and:\n"
        '    - file.hasProperty("status")\n'
        '    - status != "fin"\n'
        "formulas:\n"
        '  created_display: \'if(created, created.format("DD/MM/YYYY"), "")\'\n'
        "properties:\n"
        "  formula.created_display:\n"
        "    displayName: created\n"
        "views:\n"
        "  - type: table\n"
        "    name: All\n"
        + view_layout(with_phase, with_jira=with_jira)
        + stage_view("Todo", "todo", with_phase, with_jira)
        + stage_view("Preop", "preop", with_phase, with_jira)
        + stage_view("Mise", "mise", with_phase, with_jira)
        + stage_view("WIP", "wip", with_phase, with_jira)
        + stage_view("Probe", "probe", with_phase, with_jira)
        + stage_view("Gate", "gate", with_phase, with_jira)
    )


def workflow_rules(with_jira: bool) -> str:
    return RULES + (JIRA_RULES if with_jira else "")

JIRA_MD = """# Jira — Open Work

Live list via the community "Jira Issue" plugin — set auth once in plugin settings.
(If you hit `Search error: Missing API`, enable "Use 2025 search api" in the plugin's Account settings.)

## All projects

```jira-search
resolution = Unresolved AND assignee = currentUser() order by updated ASC
```

## Per project (compact table — replace 'project name')

```jira-search
query: status != 'done' AND assignee = currentUser() AND project = 'project name' order by updated ASC
columns: KEY, SUMMARY, UPDATED, STATUS
limit: 20
```

Scope with JQL e.g. `project = YF AND ...` or `sprint in openSprints()` (JQL has no "board" field).
"""

ENCODINGS = ("utf-8-sig", "cp874", "latin-1")


def read_text_guess(path):
    for enc in ENCODINGS:
        try:
            return path.read_text(encoding=enc), enc
        except (UnicodeDecodeError, UnicodeError):
            continue
    return path.read_text(encoding="utf-8", errors="replace"), "utf-8?replace"


def main():
    ap = argparse.ArgumentParser(description="Bootstrap the todo/ task system.")
    ap.add_argument("root", nargs="?", default=".", help="project root (default: cwd)")
    ap.add_argument("--phases", default="", help='comma list, e.g. "2,3,4"')
    ap.add_argument("--from", dest="from_file", default=None,
                    help="legacy notes file to seed inbox.md verbatim")
    ap.add_argument("--no-board", action="store_true",
                    help="skip creating todo/_board.base")
    jira_group = ap.add_mutually_exclusive_group()
    jira_group.add_argument("--jira", dest="with_jira", action="store_true",
                            help="enable Jira board and task-link support (default)")
    jira_group.add_argument("--no-jira-support", dest="with_jira", action="store_false",
                            help="omit Jira board column, jira.md, and workflow rules")
    ap.set_defaults(with_jira=True)
    ap.add_argument("--no-jira", action="store_true",
                    help="skip creating todo/jira.md while keeping Jira support")
    args = ap.parse_args()

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    root = Path(args.root)
    if not root.is_dir():
        print(f"error: project root not found: {root}")
        return 1

    phases = [p.strip() for p in args.phases.split(",")] if args.phases else []
    if any(not re.fullmatch(r"[0-9]+", p) for p in phases):
        ap.error("--phases must be comma-separated ASCII numbers, e.g. 2,3")
    created, skipped = [], []

    def note(done, msg):
        (created if done else skipped).append(msg)

    # --- read the legacy file early (before touching todo/) ------------------
    todo_root = root / "todo"
    legacy, legacy_enc = "", None
    if args.from_file:
        src = Path(args.from_file)
        if not src.is_file():
            print(f"error: --from file not found: {src}")
            return 1
        legacy, legacy_enc = read_text_guess(src)

    # On case-insensitive filesystems (Windows/NTFS, macOS/APFS) a legacy file
    # named TODO/todo at the root blocks creating the todo/ folder.
    if todo_root.exists() and not todo_root.is_dir():
        same = False
        if args.from_file:
            try:
                same = os.path.samefile(Path(args.from_file), todo_root)
            except OSError:
                same = False
        if same:
            backup = todo_root.with_name(todo_root.name + ".imported")
            n = 2
            while backup.exists():
                backup = todo_root.with_name(f"{todo_root.name}.imported-{n}")
                n += 1
            todo_root.rename(backup)
            note(True, f"file renamed: {todo_root.name} -> {backup.name} "
                       "(content seeded into inbox; safe to delete later)")
        else:
            print(f"error: a file named '{todo_root.name}' exists at the project root and blocks the todo/ folder.")
            print("       pass it as --from (it is renamed to .imported after seeding) or rename/remove it manually.")
            return 1

    # --- folders -----------------------------------------------------------
    task_dirs = [root / "todo" / f"phase-{p}" for p in phases] or [root / "todo" / "features"]
    if (root / "todo").is_dir():
        stray = sorted(d.name for d in (root / "todo").iterdir()
                       if d.is_dir() and d.name not in {"bugs", "archive"}
                       and d.name not in {x.name for x in task_dirs})
        if stray:
            print(f"warning: existing task folders {stray} do not match the requested layout — left in place, clean up manually if unintended.")
    for d in [*task_dirs, root / "todo" / "bugs", root / "todo" / "archive"]:
        if d.exists():
            note(False, f"dir  exists: {d.relative_to(root).as_posix()}")
        else:
            d.mkdir(parents=True)
            (d / ".gitkeep").write_text("", encoding="utf-8")
            note(True, f"dir  created: {d.relative_to(root).as_posix()}")

    # --- inbox -------------------------------------------------------------
    inbox = root / "todo" / "inbox.md"
    misc_in_legacy = bool(re.search(r"^##\s+Misc\s*$", legacy, re.M))
    parts = [INBOX_INTRO, "\n## General\n"]
    if legacy:
        parts.append("\n" + legacy.strip() + "\n")
    if not misc_in_legacy:
        parts.append("\n## Misc\n")
    for p in phases:
        pat = re.compile(rf"^##\s+Phase\s+{re.escape(p)}\s*$", re.M)
        if not pat.search(legacy):
            parts.append(f"\n## Phase {p}\n")

    if inbox.exists():
        note(False, "file exists: todo/inbox.md (left untouched)")
    else:
        inbox.parent.mkdir(parents=True, exist_ok=True)
        inbox.write_text("".join(parts), encoding="utf-8")
        seed = f" + seeded {len(legacy.splitlines())} lines from {args.from_file}" if legacy else ""
        enc = f" (decoded as {legacy_enc})" if legacy_enc else ""
        note(True, f"file created: todo/inbox.md{seed}{enc}")

    # --- list files --------------------------------------------------------
    for name, content in (("backlog.md", BACKLOG), ("misc.md", MISC)):
        f = root / "todo" / name
        if f.exists():
            note(False, f"file exists: todo/{name} (left untouched)")
        else:
            f.write_text(content, encoding="utf-8")
            note(True, f"file created: todo/{name}")

    # --- dashboards -----------------------------------------------------------
    if args.no_board:
        note(False, "board skipped (--no-board)")
    else:
        board = root / "todo" / "_board.base"
        if board.exists():
            note(False, "file exists: todo/_board.base (left untouched)")
        else:
            board.write_text(board_yaml(bool(phases), args.with_jira), encoding="utf-8")
            note(True, "file created: todo/_board.base (enable the Bases core plugin, refine in its editor)")

    if not args.with_jira:
        note(False, "jira.md skipped (--no-jira-support)")
    elif args.no_jira:
        note(False, "jira.md skipped (--no-jira)")
    else:
        jira_md = root / "todo" / "jira.md"
        if jira_md.exists():
            note(False, "file exists: todo/jira.md (left untouched)")
        else:
            jira_md.write_text(JIRA_MD, encoding="utf-8")
            note(True, "file created: todo/jira.md (needs the community Jira Issue plugin + auth)")

    # --- AGENTS.md -----------------------------------------------------------
    agents = root / "AGENTS.md"
    if agents.exists() and "## Todo workflow" in agents.read_text(encoding="utf-8", errors="replace"):
        note(False, "AGENTS.md already has a Todo workflow section (skipped)")
    else:
        with agents.open("a", encoding="utf-8") as fh:
            if agents.exists() and agents.stat().st_size > 0:
                fh.write("\n\n")
            fh.write(workflow_rules(args.with_jira))
        note(True, "rules appended: AGENTS.md -> ## Todo workflow")

    # --- .gitignore ----------------------------------------------------------
    gi = root / ".gitignore"
    line = "/todo/.obsidian/"
    current = gi.read_text(encoding="utf-8", errors="replace") if gi.exists() else ""
    if line in current.splitlines():
        note(False, ".gitignore already ignores /todo/.obsidian/")
    else:
        with gi.open("a", encoding="utf-8") as fh:
            if current and not current.endswith("\n"):
                fh.write("\n")
            fh.write(line + "\n")
        note(True, ".gitignore updated: /todo/.obsidian/")

    print(f"# todo-init — {root.resolve()}")
    print(f"layout: {'phase folders ' + ', '.join(phases) if phases else 'features/ (default)'}")
    for m in created:
        print(f"  + {m}")
    for m in skipped:
        print(f"  = {m}")
    nxt = ["run todo-triage on the inbox"]
    if not args.no_board:
        nxt.append("open todo/_board.base in Obsidian (enable the Bases core plugin) and refine in its editor")
    print("Next: " + "; ".join(nxt) + ".")
    return 0


if __name__ == "__main__":
    sys.exit(main())
