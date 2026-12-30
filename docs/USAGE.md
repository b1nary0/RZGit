# Using RZGit

This guide explains how to use RZGit, a git client for Linux and Windows. Each section
describes one part of the app, gives a short summary of how it works, and then says how to use it: the
menu entry, the button, the click or the keyboard shortcut. A table of every keyboard
shortcut is at the end.

RZGit runs the `git` command-line tool for everything it does. Your git configuration,
credential helpers, SSH keys and hooks therefore work exactly as they do in a terminal,
and anything you do in RZGit you could also do with `git` yourself.

The pictures were made in the Light theme. In each one, the part being described is
outlined and the rest of the window is dimmed slightly. Numbered badges mark the things
that the text refers to by number.

**Contents**

1. [Opening repositories and windows](#opening-repositories-and-windows)
2. [The window, its panels and its layout](#the-window-its-panels-and-its-layout)
3. [The Controls panel](#the-controls-panel)
4. [History](#history)
5. [Changes and commits](#changes-and-commits)
6. [Diffs](#diffs)
7. [Commit Details and Commit Files](#commit-details-and-commit-files)
8. [Branches](#branches)
9. [Stashes](#stashes)
10. [Worktrees](#worktrees)
11. [Fetch, Pull and Push](#fetch-pull-and-push)
12. [Settings and themes](#settings-and-themes)
13. [Keyboard shortcuts](#keyboard-shortcuts)

## Opening repositories and windows

RZGit shows one repository per window. You can open as many windows as you like, each on
its own repository or worktree, and they work independently of each other: staging,
committing or switching branches in one window never affects another.

![The File menu](screenshots/menu-file.png)

- **File → Recent Repositories**, the first item, lists the repositories you have
  opened, with the one you used last at the top. Each entry has a submenu with **Open in
  Current Window**, **Open in New Window** and **Remove from List**. When two entries
  share a folder name, each also shows the folder it is in, such as "RZE — ~/dev". A
  folder that no longer exists is marked "(missing)" and can only be removed. **Clear
  Recent Repositories** empties the list.
- **File → Open Repository…** (Ctrl+O) asks for a folder and opens it in the current
  window. The same button is the first one in the Controls panel.
- **File → Open Repository in New Window…** (Ctrl+Shift+O) asks for a folder and opens it
  in a new window, which appears beside the current one.
- **File → Refresh** (F5) reads the repository again. You rarely need it, because each
  window notices changes on disk by itself, including those made by `git` in a terminal.
- **File → Quit** (Ctrl+Q) closes every window. Closing a single window closes only that
  one.

A worktree is never shown in two windows at once. If you open a repository that another
window already shows, RZGit brings that window to the front instead of opening it again.

When RZGit starts, it reopens the repository you used last. You can also name a
repository on the command line, for example `rzgit ~/dev/project`, and it opens that one
instead. The window's title is the repository's name, and the status bar at the bottom
shows its folder, the current branch, the number of commits and the number of changed
files.

Beside the version in its bottom-right corner, a small circle says whether this RZGit is
the newest version: a white check on green if it is, a white arrow on orange if a newer
one is out. Hover over it to see both versions, when RZGit last checked and when it
checks next. RZGit checks by fetching `main` from its own checkout's `origin`: when it
starts, an hour after each check, when you click the circle, and whenever a fetch, pull
or push in RZGit succeeds. It never asks for a password. Until the first answer, or when
a check fails (no network, or the SSH key isn't in the agent yet), the circle is a grey
"?", and hovering over it says why. Once the key is in the agent, a fetch in RZGit, or a
click on the "?", checks again. If RZGit isn't run from a git checkout it can't check,
and the circle doesn't show. To update, pull RZGit's checkout and restart it.

### Repositories you trust

A repository's own settings and hooks can run programs: a filter when RZGit reads a file,
a hook when you stage or switch, a command when you fetch. That is fine in your own work,
but not in a folder you just downloaded. So the first time you open a repository, RZGit
looks at its settings first:

- If nothing in them runs a program, it opens as usual and is remembered as trusted. You
  see nothing.
- Otherwise RZGit asks first, listing what it found (such as "hook post-checkout" or
  "core.sshcommand = ./ssh"). **Trust and Open** opens it and remembers it; **Cancel**,
  the default, opens nothing.
- A folder that belongs to another user gets the same question. Trusting it lets RZGit
  in without changing your git settings.

Trust is kept per repository, so all its worktrees share it, and you are asked only once.
Your own git settings (in your home folder) are never listed.

## The window, its panels and its layout

![The main window with its parts numbered](screenshots/overview.png)

The window is divided into three areas. The **Controls** area runs across the top (1).
The **Sidebar** is on the left and holds the panels for branches and files. The **Main
pane** holds the larger panels. With the Standard layout, the panels are:

| | Panel | What it shows |
|---|---|---|
| 1 | Controls | Buttons for Open Repository, Refresh, Fetch, Pull and Push, and the branch button on the right. |
| 2 | Branches | The local branches. The current branch is in bold. |
| 3 | Worktrees | The repository's worktrees. It only appears once there are at least two. |
| 4 | Stashes | The stashes, newest first. |
| 5 | Unstaged Files | Files with changes that are not staged yet, including new files. |
| 6 | Staged Files | Files with staged changes. It only appears when something is staged. |
| 7 | Commit | The message of the commit you are writing, at the bottom. It only appears when something is staged. |
| 8 | History and Diff | The list of commits, and the changes in the selected file, as two tabs. |
| 9 | The status bar | The folder, the branch, the number of commits and the number of changed files. The version of RZGit is in its bottom-right corner, with a green check if it's the newest version, an orange arrow if a newer one is out, or a grey "?" while it has no answer. Click it to check now. |

**Commit Details** and **Commit Files** are two more panels, which appear when you select
a commit. They are described in [Commit Details and Commit Files](#commit-details-and-commit-files).

**Panels that appear and disappear.** Several panels collapse when they have nothing to
show, so that the others get the space. Staged Files and Commit appear as soon as
something is staged. Worktrees appears when the repository has a second worktree. When
you select a commit in History, Commit Files takes the place of Unstaged Files, Staged
Files and Commit, and the three come back when you select Uncommitted changes again.

**Panels sized to fit.** In the Sidebar, each panel is as tall as its list needs: a
Stashes panel with two stashes is two rows tall, and an empty one shows just its
message. Branches takes the height that is left (in a commit's own window, Commit
Details does). When the lists need more than the
Sidebar has, every panel shrinks in proportion and scrolls. The sizes follow as the
lists change. Drag the line between two Sidebar panels to size them yourself: that
column then keeps your sizes, also after a restart, until **View → Reset Layout**.

**A panel's menu.** A panel's title bar has a **⋯** button on its right with that panel's
own commands, such as its sort order. When a panel is a tab, right-click the tab to get
the same menu.

**Moving panels.** Drag a panel by its title bar, or by its tab, and drop it onto another
panel. While you drag, a highlighted area shows where the panel will go: beside the
panel under the pointer, above or below it, or into it as a tab. You can also drop a
panel onto an empty Sidebar or Main pane. The Controls panel stays where it is.

**Reordering tabs.** Drag a tab along its tab bar to move it among the other tabs. You
can also right-click a tab and choose **Move Left** or **Move Right**, or press
Ctrl+Shift+PgUp or Ctrl+Shift+PgDown to move the current tab of the tab group you are
working in.

![The View menu](screenshots/menu-view.png)

**Layouts.** **View → Layout** switches between three built-in layouts:

- **Standard** puts every panel of the Sidebar in one column on the left.
- **Sidebar Tabs** puts Branches, Worktrees, Unstaged Files and Stashes in tabs on the
  left, above Staged Files and Commit.
- **Stacked** puts the Main pane across the top, with the branches and files side by side
  below it.

In each of them, Commit is the bottom panel of the Sidebar, directly below Staged Files.

**Save Layout As…** saves the current arrangement under a name of your choice, and that
name then appears in the Layout menu of every open window. **Manage Layouts…** renames and deletes the layouts
you have saved. **View → Reset Layout** goes back to the Standard layout. The layout
and the window's size are saved when you close the window, and they come back the next
time you start RZGit.

**Hiding panels.** **View → Panels** has an entry for each panel. Uncheck one to hide that
panel, and check it again to bring it back where it was. The Controls panel and the last
visible panel can't be hidden.

**Columns.** Lists with labelled columns let you change them:

- Drag the line between two column labels to resize those two columns. Double-click the
  line to fit the column to its contents.
- Right-click the column labels to show or hide columns, or to choose **Reset Column
  Widths**. The main column of each list is always shown.
- Click a column label to sort the list by that column, and click it again to reverse the
  order. An arrow marks the column the list is sorted by. Not every column sorts.

Your column choices, sort orders and groupings are saved for each panel.

**Sorting.** Lists that can be sorted have a **Sort By** submenu in their panel menu. It
offers the panel's orders and, below them, **Reversed**.

**Grouping.** The file panels, Branches and Stashes have a **Group By** submenu just above
Sort By. It puts the rows under headings, such as Modified and Untracked, and **None**
turns it off. Each heading shows how many rows it holds, and its arrow, or a
double-click, folds it. The sort order applies inside each group, and Reversed reverses
only the rows inside each group, not the order of the groups.

## The Controls panel

![The Controls panel, its buttons numbered](screenshots/controls.png)

The Controls panel holds the buttons you use most often. **Open Repository** (1) and
**Refresh** (2) work as in the File menu. **Fetch** (3), **Pull** (4) and **Push** (5) are
described in [Fetch, Pull and Push](#fetch-pull-and-push).

The **branch button** (6) on the right shows the current branch. When HEAD is detached, it
shows "detached at" and the commit's short hash instead. Click it to open a list of the
local branches, and choose one to switch to it. **New Branch…** at the bottom of the list
makes a new branch from the current one.

Below the local branches, each remote has a submenu with its branches, such as
**origin**. Choose one to make a local branch of the same name that follows it, and
switch to it. RZGit asks first, as it does for any switch. If a local branch already
follows that remote branch, choosing it switches to that branch instead. If a local
branch of that name follows something else, the entry is disabled and says "(local
branch exists)", so your branch is never changed.

Below them, **Open in New Window** lists the local branches again. Choose one to open it
in a window of its own, as [the Branches panel's menu](#branches) does.

When there are more than 15 branches, local and remote together, the list has a filter
box at the top. Type part of a branch name to narrow the list, remote branches and
**Open in New Window** included, and press Enter to switch when only one branch is left.

## History

![The History panel](screenshots/history.png)

History lists the commits of the current branch, that is every commit reachable from
HEAD, newest first. Its columns are **Graph**, **Subject**, **Author**, **Date** and **Commit**
(the short hash).

- **Uncommitted changes** (1) is always the first row, and it is selected when the window
  opens. It stands for the changes in your working folder, and selecting it shows the
  Unstaged Files, Staged Files and Commit panels. It stays pinned at the top while you
  scroll, so you can always go back to it with one click.
- **The branch graph** in the Graph column draws a dot for each commit and lines that join
  each commit to its parents, in a separate colour for each line of development.
- **Ref labels** (2) sit on the graph and name the branches, remote branches, tags and
  stashes that point at a commit in the list. A stash's label is on the commit it was made
  from. A commit with several of them shows one label and a
  "+N" count for the rest. Hover over the label to see all of them. A local branch and its
  remote branch on the same commit share one label, such as "main ⇄ origin". The current
  branch's label is in bold. To hide the labels, hide the Graph column.
- **Line labels.** When you scroll past the commit where a line of the graph begins,
  that commit's label stays at the top of its line, so you can still see which branch
  you are looking at. This is the first row below Uncommitted changes. Only lines that
  begin at a commit with a ref label get one; a merged branch's line is labelled only
  if its branch still points at its last commit. Click a line label to select that
  commit and scroll up to it. Hover over it to see all its names. A line label that
  doesn't fit beside the others is left out; widen the Graph column to see it.
- **The Graph column's width** fits the widest graph and label among the loaded commits,
  so it doesn't change while you scroll. It widens or narrows as branches and tags come
  and go. Once you resize it yourself, your width is kept; double-click its edge or
  choose **Reset Column Widths** to fit it again.
- **Column labels** (3) resize, hide and show columns as described in
  [Columns](#the-window-its-panels-and-its-layout). History always keeps the order of the
  commits, so its labels don't sort.

Select a commit to see its details and its files, as described in
[Commit Details and Commit Files](#commit-details-and-commit-files). Double-click a
commit, press Enter on it, or right-click it and choose **Open in New Window** to see it in
[a window of its own](#a-commit-in-its-own-window).

The right-click menu of a commit with ref labels also has a submenu for each branch,
remote branch, tag and stash they name, even those hidden behind "+N":

- **A branch** has the commands of its menu in [Branches](#branches).
- **A remote branch** has **Switch to New Branch**, which works as choosing it in
  [the branch button](#the-controls-panel) does, **Delete from origin…** and **Copy Name**.
  Delete from origin… asks first, then deletes the branch on the remote, for everyone who
  uses it. Local branches that track it stay. It's greyed out for the remote's default
  branch, and while a fetch, pull or push is running.
- **A tag** has **Delete Tag…**, which asks first, and **Copy Name**. Deleting a tag
  doesn't delete its commit, nor a copy of the tag on a remote.
- **A stash** has the commands of its menu in [Stashes](#stashes).

**Order.** History lists commits by date. **View → Topological Order**, which is also in
History's tab menu, never shows a commit before all of its children and keeps each line
of development together, as `git log --topo-order` does.

**Long histories** are read a page at a time as you scroll down, so even a very large
repository opens quickly. The status bar shows the total number of commits.

**Back to top.** When you have scrolled down, a **↑ Back to top** button floats over the
list. If new commits arrive while you are scrolled down, it says how many, for example
"↑ 3 new commits". Click it, or press Ctrl+Home, to go back to the top.

**Dates** are in your local time, in the *Date format* setting described in
[Settings and themes](#settings-and-themes). Point at a date to see the time as it was
recorded, with its time zone offset.

**Finding commits.** Press Ctrl+F in History to open the find bar (1) at its bottom.

![History filtered by a search](screenshots/history-filter.png)

History then shows only the commits that match what you type, newest first. The search
looks through every commit, not only the ones loaded so far. While it runs, the bar says
"Searching…"; then it shows how many commits matched, such as "12 commits".

- A commit matches when its whole message (the subject and the rest), its author's name
  or email, or one of its branches or tags contains your text. With several words, a
  commit matches when it contains every one of them, in any order and in any of those
  places: "parser tabs" finds "Fix the parser" with "It crashed on tabs" in its
  message. With **.\*** on, the whole text is one regular expression. Typing 4 or more
  characters of a commit's hash, from its start, finds that commit too.
- Where a word is in the Subject or Author column, it is highlighted.
- The commit you had selected stays selected if it matches. Otherwise the first match is
  selected once the search is done, and its details and files are shown.
- Press Enter, F3 or the **↓** button to select the next commit in the list, and
  Shift+Enter, Shift+F3 or **↑** for the previous one. The selection wraps around at the
  ends.
- The toggles **Aa** (match case), **W** (whole words only) and **.\*** (a regular
  expression) work as in the [Diff panel's find bar](#diffs), and are shared with it.
- While History is filtered, Uncommitted changes and the branch graph are hidden. The
  branch and tag labels are still shown.
- Clear the field to see every commit again. Press Esc or click **×** to close the find
  bar. History comes back with the commit you selected still selected and scrolled into
  view.

## Changes and commits

![Unstaged Files, Staged Files, Commit and the Diff of a file](screenshots/changes.png)

Git keeps your work in three places: the files in your working folder, the *index* of
changes you have staged for the next commit, and the commits themselves. RZGit shows the
first two as two lists and gives you a panel to write the commit.

- **Unstaged Files** (1) lists the files whose changes are not staged yet, including new
  files that git doesn't track.
- **Staged Files** (2) lists the files whose changes are staged.
- **Commit** (3) is where you write the commit message.
- **Diff** (4) shows the changes in the file you select.

A file with both staged and unstaged changes is listed in both panels. Each file shows a
status letter on the right: **M** for modified, **A** for added, **D** for deleted, **R**
for renamed, **C** for copied, **T** for a changed file type, **U** for a file git doesn't
track yet, and **!** for a conflict. Hover over a file to see the full word.

**Files as a tree.** **View → Show Files as Tree**, which is on by default, shows the files
under their folders. A chain of folders that each hold only one folder is shown as one
row, such as `src/rzgit/ui`. Click a folder's arrow to fold it, and it stays folded
while RZGit runs. Selecting a folder selects every file under it, so you can stage or
unstage a whole folder at once. Turn the option off to see one full path per row instead.
Each of the three file panels can be sorted by **Name** or **Status**, and grouped by
**Status**: Conflicted, Modified, Type changed, Added, Deleted, Renamed, Copied and
Untracked. In a tree, each status heading has its own folders. Select a heading to select
all its files, to stage or unstage them together.

**Staging.** Select one or more files with the mouse, using Ctrl and Shift to select
several, and then:

- Double-click them, or press Enter, to move them to the other list: unstaged files are
  staged, and staged files are unstaged.
- Use **Repository → Stage** (Ctrl+S) or **Repository → Unstage** (Ctrl+U).
- Use **Repository → Stage All** (Ctrl+Shift+S) or **Repository → Unstage All**
  (Ctrl+Shift+U) to stage or unstage every change at once.

After you stage files, they stay selected in Staged Files, so you can unstage them again
straight away if you change your mind. You can also stage or unstage single hunks or lines
from the Diff panel, as described in [Diffs](#diffs).

![The menu of Unstaged Files](screenshots/files.png)

Right-click a file to get the same commands. Unstaged Files offers **Stage**, **Discard
Changes…** and **Stage All**, and Staged Files offers **Unstage** and **Unstage All**.

**Opening files in VS Code.** **Open with VS Code**, at the bottom of the right-click
menu, opens the selected files in VS Code. It opens files only: a selected folder adds
nothing. The files open in the VS Code window of this worktree, never in another
project's window. When the repository tracks exactly one `*.code-workspace` file, RZGit
opens this worktree's copy of it; otherwise it opens the worktree's folder. If no window
has it open, VS Code opens a new one. If you have the worktree open as a *folder* and the
repository has a workspace file, VS Code opens a second window for the workspace, because
it can't be asked what it has open. Open the workspace file instead to use one window. A
file that is no longer in the working tree (deleted, for example) is skipped. When none
of the selected files is there, the entry is greyed out, and its tooltip says why. The
*VS Code command* setting (Settings → Tools) says which command starts VS Code.

**Discarding.** **Repository → Discard Changes…** (Ctrl+Backspace) throws away the unstaged
changes of the selected files. It lists the files and asks you to confirm first, because
this can't be undone. Staged changes are kept, and new files that git doesn't track are
moved to the trash (the Recycle Bin on Windows) rather than deleted.

![The Repository menu](screenshots/menu-repository.png)

**Committing.** Type a one-line summary in the Commit panel's first field and, if you
like, a longer description in the field below it. Pressing Enter in the summary moves to
the description. The counter inside the summary field shows its length, and it changes
colour past 72 characters, which is longer than most tools show in one line. Then click
the button at the bottom, press Ctrl+Enter, or use **Repository → Commit**. The button
says what is still needed: "Stage Files to Commit", "Type a Message to Commit", or, when
everything is ready, "Commit 3 Files". After a successful commit, both fields are cleared.

**Drafts.** A message you have started is saved as you type, for each repository. It is
still there after you switch to another repository or restart RZGit.

**Amending.** Check **Amend** beside the Commit button, or use **Repository → Amend Last
Commit**, to replace the last commit instead of adding a new one. The fields then show the
last commit's message, which you can edit. The button reads "Amend Last Commit", or, when
something is staged, "Amend with 3 Files", and it adds the staged changes to that commit.
If the last commit has already been pushed, RZGit asks before amending it, because the
remote keeps the old commit and pushing the branch would then need a force push. Uncheck
Amend to get your own draft back.

## Diffs

![The Diff panel, with the find bar open](screenshots/diff.png)

The Diff panel shows the changes in the file you select in any of the file panels. The bar
at the top names the file and says whether you are looking at its unstaged or staged
changes, or at a commit (1). Removed lines are red and marked **−**, added lines are green
and marked **+**, and the words that changed within a line are highlighted more strongly.
Each group of changes shows 3 unchanged lines above and below it. The **Context** box in
the bar shows more: type a number and press Enter, or use its arrows. It is the *Diff*
settings' **Context lines above and below a change**, so every Diff panel and the Settings
window show the same number, and the lines you were looking at stay in view. Groups of
changes stay the same whatever that number is, and a line between two groups shows only
once. While **Show Whole File** is on, the box is off: every line already shows.

**Hunk headers.** A full `@@` line, git's hunk header, means lines are skipped above that
group of changes. Where none are, as in the whole file or where a larger Context makes two
groups share the unchanged lines between them, the **Hunk Headers** button in the bar (also
**View → Hunk Headers**) chooses how each group starts: **Full** shows git's `@@` lines,
**Slim** (the default) shows a thin row just above the group's changes, and **Off** shows
nothing.

**Next and previous difference.** The **↓** and **↑** buttons in the bar, **View → Next
Difference** (F7) and **View → Previous Difference** (Shift+F7) move to the next or previous
block of changed lines: lines added or removed in a row. They go from the text cursor while
it is on screen, otherwise from the top of the view. The block's first line lands a third
of the way down, with the cursor on it, and the Diff panel comes to the front if History
was. At the last block **↓** is off, and at the first **↑** is off. Side by side, the cursor
stays on the side you clicked when that side has the change.

**Side by side.** **View → Side by Side Diff**, or the **Side by Side Diff** button (3),
shows the old file on the left and the new file on the right. Uncheck it to see one column
with both line numbers. A file that was added or deleted as a whole always shows in one
column, because one side would be empty.

**Whole file.** **View → Show Whole File**, or the **Show Whole File** button (2), shows
every line of the file with the changes highlighted where they are, instead of only the
changes and a few lines around them. While it is on, long stretches of unchanged lines can
be folded. Click the **▾** mark beside such a stretch to fold it into one "⋯ N unchanged
lines" row, and click that row to unfold it. Right-click for **Fold All Unchanged** and
**Unfold All**. The *Diff* settings say how long a stretch must be and whether files open
folded.

**A word's other occurrences.** Double-click a word in the diff to see where else it
appears: every other occurrence of it in the diff shown is filled in grey, on both sides of
a side-by-side diff, and marked across the overview strip beside the scroll bar, so one far
down is easy to find. Only whole words count, with the same capitals: double-clicking
`count` doesn't light up `counter` or `Count`. Occurrences in folded lines are marked on the
strip at their fold. The highlights stay while the word stays selected and go with the next
click, another selection or another file. Find's matches show over them.

**A diff in its own window.** The **Open in New Window** button at the end of the bar,
also at the bottom of the diff's right-click menu, shows the file's diff alone in a window
of its own: a Diff panel and nothing else. It keeps showing that file whatever you select in
the main window, and it stays up to date: when you stage the file it shows the staged
changes, and when no changes are left it says so. Its Side by Side, Whole File and Hunk
Headers start as the window you opened it from had them, then are its own; Context is the
same in every Diff panel. Opening the same diff
again brings its window to the front. A commit window's Diff has the button too. Diff
windows close when their main window closes or opens another repository.

**Syntax colours.** Code is coloured by its language, the way an editor colours it:
keywords, strings, comments, numbers, the names of functions and classes where they're
defined, and operators each have their own colour. The language comes from the file's name;
a file whose language isn't known shows in the plain text colour. Each side of a hunk is
coloured as one piece of code, so a string or comment over several lines is coloured right
inside the hunk (a hunk that starts inside one can begin wrong). A line over 1,000
characters stays plain. Lines are coloured as they come into view, so after a jump far down
a long file the colours can take a moment to appear. Turn it off with *Colour code by its
language* in the *Diff* settings.

**Overview bar.** A thin bar beside the scroll bar shows the whole diff at once, from top
to bottom. Removed lines are marked on its left half and added lines on its right half,
in their colours, and the part on screen is outlined. Click the bar to jump to that place,
or drag along it to scroll. It maps the rows as they show, with folded stretches as one row
each, so a click always lands on the mark you clicked. Side by side, one bar beside the
right side's scroll bar marks both sides.

**Staging hunks and lines.** In a diff of unstaged or staged changes, each group of
changes (a *hunk*) has a **Stage Hunk** or **Unstage Hunk** link on the right of its header
(4). To work with single lines, click a changed line in the line-number area to select
it. Drag to select several lines, Shift-click to extend the selection, or Ctrl-click to
add or remove one line. Each changed line has a small **Stage** or **Unstage** button at
the left edge, which shows while the pointer is over the line and on every selected line.
Clicking it stages or unstages that line, or all the selected lines if it is one of
them. Right-click the diff for **Stage Hunk** and **Stage Selected Lines** (or **Unstage
Hunk** and **Unstage Selected Lines** for staged changes) and, for the unstaged changes of
a tracked file, **Discard Hunk…** and **Discard Selected Lines…**, which ask before they
discard anything. The diff of a commit is read-only. **Open with VS Code**, at the bottom
of the menu, opens the file in VS Code at the line under the pointer (see *Opening files
in VS Code* above). The line number comes from the diff, so in a staged or commit diff it
can be a little off if the file has changed since.

**Going to a definition in VS Code.** Put the text cursor on a name in the diff, such as
a function, class or variable, and press **F12**. Or right-click the name and choose
**Go to Definition in VS Code**. VS Code comes to the front, in the window of this
worktree (opening it if need be), and shows where that name is defined, using VS Code's
own language support:

- It always goes to the definition: for a C++ function declared in a header, the
  function body, not the declaration.
- RZGit looks for the name in the file as it is now, near the diff's line. If it has
  moved, for example in an old commit's diff, VS Code searches the workspace for a symbol
  with exactly that name. Only if different symbols have that name does it let you pick
  one.
- On KDE with Wayland, the desktop doesn't let VS Code come to the front by itself: its
  taskbar entry asks for attention instead.
- If no window of this worktree is open, VS Code opens one with the file at the name, and
  goes to the definition once it's ready. That can take a few seconds, while its language
  support starts. If you close the window before then, it stays closed. If nothing is
  found, VS Code says so.
- This needs the small **RZGit extension** in VS Code. The first time you press F12
  without it, RZGit offers to install it. You can also install it, or install it again
  after an update, from **Settings → Tools → VS Code extension: Install…**. Windows
  that are already open start it at once; after an update, they use the new version
  after *Developer: Reload Window*. It also works in a folder you haven't trusted
  (Restricted Mode), as far as the language support there does.
- Without the extension, VS Code opens the file with the cursor on the name. Pressing F12
  there goes to its definition.
- The extension listens only for RZGit, on a socket that only your user can open, and
  only opens files of its own workspace. If the socket's folder belongs to another user,
  or other users could open it, neither side uses it: VS Code opens the file at the name
  instead, and the log says why.

**Selecting and copying text.** You can select the diff's text like text in an editor:
drag to select, double-click a word, or triple-click a line. Ctrl+A selects all the text
of one side, and Ctrl+C or **Copy** in the right-click menu copies the selected code
without line numbers or **+** and **−** marks. Esc clears the selection.

**Copying or saving a patch.** The right-click menu of any diff, a commit's too, has
**Copy as Patch** and **Save as Patch**, each with **Hunk** (the hunk under the pointer),
**Selected Lines** (the same lines **Stage Selected Lines** takes) and **File**. Ctrl+Shift+C
copies the selected lines. The patch is one that `git apply` accepts on the file as it was
before the change, with three lines of context around each change, whatever the diff shows.
A patch of a new file creates it, and one with all of a deleted file deletes it. **Save as
Patch** asks where to save, suggesting the file's name with `.patch` added, in the folder
you last saved a patch to (your home folder the first time), and the status bar says
where it went. If the name you choose is a link, RZGit says where it leads and asks before
writing there. A renamed file, or one with text that isn't UTF-8, can't be made into a
patch.

**Find.** Press Ctrl+F in the Diff panel to open the find bar (5) at its bottom. The search
runs as you type, highlights every match, and shows a count such as "1 of 4".

- Press Enter, F3 or the **↓** button for the next match, and Shift+Enter, Shift+F3 or
  **↑** for the previous one. The search wraps around at the ends.
- The toggles beside the field are **Aa** (match case), **W** (whole words only) and
  **.\*** (a regular expression).
- **Keep** keeps the search open when you select another file, and searches that file.
  Without it, the find bar closes when you change files.
- Press Esc or click **×** to close the find bar.

**Large diffs.** A diff longer than the limit in the *Diff* settings shows "Large diff"
with a **Show Anyway** button, so a huge file doesn't slow the app down by accident. A
diff over 1 MB says "Large diff (over 1 MB)": RZGit stops reading it there, without
counting its lines. When the whole file is too large, **Show Changes Only** turns Show
Whole File off. Binary files show "Binary file" instead of a diff.

**Very long lines.** A line longer than 10,000 characters, such as a minified script on
one line, shows its first 10,000 and "… (n more characters)". Copy, staging, discarding
and patches still use the whole line. Find searches only the part that is shown.

## Commit Details and Commit Files

![A selected commit, its details and its files](screenshots/commit-details.png)

When you select a commit in History (1), two more panels appear.

**Commit Details** (2), at the bottom of the main pane, shows the commit's summary and
message, and a **Details** section with its **SHA**, **Parents**, **Refs**, **Author** and,
when it differs, **Committer**, with their dates in your local time and the *Date format*
setting's format. Point at a date to see it with its time zone offset. The **Copy** button
beside the SHA copies the full hash.
The message is rejoined into paragraphs that fit the panel: lines the author wrapped by
hand are joined, while lists, indented lines and trailers such as `Co-Authored-By:` keep
their own lines. For a stash, **Based on** takes the place of Parents: the commit the stash
was made on. A parent that is loaded in History is a link: click it to select that commit. You can
select any text with the mouse and copy it with Ctrl+C. Right-click the summary or the
message for **Copy Selection**, **Copy Message (Git Format)**, which copies the message
with git's own line breaks, and **Select All**. Right-click a parent for **Copy SHA**.
In a wide window, the message and the details sit side by side.

**Commit Files** (3) lists the files the commit changed, in the same way as Unstaged
Files. Select a file to see its changes in the Diff panel. Right-click a file for **Open
with VS Code**, which opens the file as it is in your working tree now, not as it was in
the commit.

Select **Uncommitted changes** at the top of History to go back to your own work.

### A commit in its own window

![A commit in a window of its own](screenshots/commit-window.png)

To keep a commit in view while you go on working, double-click it in History, press
Enter on it, or right-click it and choose **Open in New Window**. A stash opens the same
way from the Stashes panel. The new window shows the commit's files above its details,
and the changes of the selected file beside them.

- The window has its own selection: choosing a file there doesn't change the main
  window, and the main window can move on to other commits.
- It starts with the main window's diff view, such as side by side or whole file, and
  the buttons above its diff change it for that window only.
- **Open with VS Code** and **Go to Definition in VS Code** (F12) work there as in the
  main window, in VS Code's window of the main window's worktree.
- A stash shows all its files there, the untracked ones too.
- Opening a commit that already has a window brings that window to the front.
- The title is the commit's short hash and subject, or the stash's name and message,
  then the repository's name. If the commit leaves the history, for example after an
  amend or a rebase, or the stash is dropped, the window keeps showing it and its title
  ends with "(no longer in history)".
- It closes when its main window closes or opens another repository. It opens at the
  size the last one had.

## Branches

![The Branches panel and a branch's menu](screenshots/branches.png)

The Branches panel lists the local branches, with the current one in bold. **Sort By** in
its panel menu offers **Name** and **Last Commit**. **Group By** offers **Prefix**, the part
of the name before the first `/` (such as `feature/`, with the branches that have none
under **Other**), and **Merged**, which shows the branches not merged into the current
one first.

The current branch is always the first row, whatever the order or grouping, above the
headings. When HEAD is detached, the first row is "HEAD (detached at *sha*)" instead.

- Double-click a branch to switch to it.
- Right-click a branch for its menu: **Open in New Window**, **Switch to** the branch,
  **New Branch from** it, **New Worktree from** it, **Rename** it, **Delete** it, and the
  **Merge / Rebase** submenu, which can merge the branch into the current one or rebase
  the current branch onto it. **Copy Name** copies the branch's name. Commands that can't
  apply to the current branch are disabled and say "(current branch)".
- **Open in New Window** shows the branch in a window of its own. A window shows a
  worktree, so if the branch is checked out in another worktree, that worktree's window
  opens, or comes to the front if it's already open. If no worktree has the branch, the
  New Worktree dialog opens with the branch filled in, ready to make one; leave **Open
  it** checked to open it in a new window. The current branch is already in this window,
  so its entry is disabled. Remote branches don't have it: check one out first.

RZGit asks before each of these commands, and the button that confirms names the command.

- **Switching** with uncommitted changes offers **Bring Changes**, which lets git carry
  them over to the other branch, or **Stash and Switch**, which first puts all of them,
  new files included, in a stash. RZGit checks with git before it asks, and the box says
  what it found:
  - If git can take your changes to the other branch as they are, the box says so, and
    **Bring Changes** is the default: press Enter and your changes stay in your working
    tree.
  - If some of your files differ on the other branch, git can't bring them. The box lists
    those files, **Bring Changes** is greyed out, and **Stash and Switch** is the default.

  A stash made this way stays in the Stashes panel for you to apply later. If the branch is
  checked out in another worktree, git can't switch to it here, so RZGit says where it is
  and offers **Open in New Window** to show that worktree.
- **New Branch…** asks for a name, and **Switch to it**, which is checked, switches to
  the new branch straight away.
- **Delete…** deletes the branch in this repository. If the branch tracks a branch on a
  remote, the box also offers **Also delete origin/x on origin**, unticked. Tick it to
  delete the remote copy too, once the local delete has worked. The remote's default branch
  is never offered, and if the remote copy is already gone, the box says so. Delete asks
  again with **Delete Anyway** if the branch has commits that aren't merged into the
  current branch, and says whether those commits are still on the remote copy or would be
  lost.
- **Merge** and **Rebase** stop and change nothing if git reports a conflict. Rebase also
  warns that it rewrites the commits of the current branch.

You can also switch branches and make new ones with the branch button in the Controls
panel, as described in [The Controls panel](#the-controls-panel).

## Stashes

![The Stashes panel and a stash's menu](screenshots/stashes.png)

A stash puts your uncommitted changes aside so that you can work on something else and
bring them back later. The Stashes panel lists them, newest first, with their message,
the branch they were made on, and their age. **Sort By** offers **Age**, **Message** and
**Branch**, and **Group By** offers **Branch**.

- **Stash Changes…**, the button above the list and also in the Repository menu, asks for
  an optional message and whether to **Include untracked files**, then stashes all your
  changes.
- Select a stash to see its files in Commit Files, its details in Commit Details, and its
  changes in the Diff panel. Its label also appears in History on the commit it was made
  from.
- Double-click a stash, press Enter on it, or choose **Open in New Window** in its menu to
  see it in [a window of its own](#a-commit-in-its-own-window).
- Right-click a stash for **Apply**, which brings its changes back and keeps the stash,
  **Pop**, which brings them back and removes the stash, and **Drop…**, which deletes the
  stash after asking. Apply and Pop need a working folder without changes, and they are
  disabled until you have committed or stashed your current changes.

## Worktrees

![The Worktrees panel and a worktree's menu](screenshots/worktrees.png)

A worktree is a second working folder of the same repository, with a different branch
checked out, so that you can work on two branches at once. The Worktrees panel lists them,
with the worktree this window shows first, then the main worktree. It appears once the repository has more than one worktree,
and **Repository → Show Worktrees** (Ctrl+Shift+W) brings it to the front.

For each worktree, the panel shows its **Name**, its **State** (such as "clean" or "3
changed files"), and **↑↓**, how many commits its branch is ahead of and behind its
upstream, in the same colours as the counts on Pull and Push. The **Branch** and **Path** columns are hidden at first; right-click the column
labels to show them. The worktree this window shows is in bold. **Sort By** offers **Git
Order**, **Recently Used** (the default), **Name**, **Branch** and **Path**; this window's
worktree and the main one stay at the top in every order.

- Double-click a worktree, or select it and press Enter, to open it in a window of its
  own.
- Right-click a worktree for **Open in New Window**, **Open in This Window**, **Open
  Folder**, which opens it in your file manager, **Open Terminal**, and **Remove…**.
- The panel menu has **Open**, **New Worktree…**, **Prune Missing Worktrees…**, which
  cleans up the records of worktrees whose folders are gone, and **Refresh**.

**New Worktree…**, also in the Repository menu and in a branch's right-click menu, asks
for an **Existing branch** or a **New branch** with its start point, and for the folder,
which it suggests beside the main repository. With **Open it** checked, the new worktree
opens in a window of its own.

**Remove…** deletes the worktree's folder and keeps its branch. If the worktree has
changes, RZGit asks again with **Remove Anyway**, because they would be lost. The main
worktree, a locked worktree, and the worktree of the window you are in can't be removed.

**Open Terminal** starts the terminal named in the *Terminal command* setting. When that
is empty, it uses `$TERMINAL`, and then the first of `konsole`, `gnome-terminal`,
`xfce4-terminal` and `x-terminal-emulator` that is installed. On Windows these are Windows
Terminal (`wt`), PowerShell (`pwsh`, then `powershell`) and `cmd`.

## Fetch, Pull and Push

These commands talk to your remotes. They are in the Repository menu and in the Controls
panel, and the status bar shows their progress while they run. While one of them runs,
its menu entry and button say so ("Fetching…", "Pulling…" or "Pushing…"), and choosing
it again cancels the command. Only one of them runs at a time.

On the Pull and Push buttons, how far the branch is behind (**↓**) or ahead (**↑**) is
coloured, so it stands out: the count behind in blue, the count ahead in violet (orange
with colour-blind friendly colours). It is greyed out with its button.

**Fetch** downloads new commits from every remote without changing your branches.

**Pull** brings the current branch up to date with its upstream branch. When the branch is
behind, the button shows how far, for example **Pull ↓3**. If you have uncommitted
changes, RZGit first asks whether to **Stash and Pull**, which stashes them and puts them
back afterwards, or **Pull with Changes**, which leaves them to git. If your branch and its
upstream have both moved on, it asks whether to **Rebase** or **Merge**. A pull that would
cause a conflict stops and changes nothing.

**Push** sends the current branch to its upstream. When the branch is ahead, the button
shows how far, for example **Push ↑2**. If the branch doesn't have an upstream yet, RZGit
asks before pushing it to a remote and setting it up to track that branch. RZGit never
forces a push. If the remote rejects it, the error is shown and nothing changes.

To see which commits a push would send, right-click the **Push** button. The menu lists
them, newest first, by their short hash and subject: the commits on the current branch
that aren't on its upstream yet, or, if the branch doesn't have an upstream, the commits
that aren't on any remote. It shows up to 50 and then how many more there are, or
**Nothing to push**. Choose a commit to select it in History.

## Settings and themes

**Themes.** **View → Theme** chooses **System**, which follows your desktop's setting,
**Light** or **Dark**. **Colour-blind Friendly Colours**, in the same menu, shows added and
removed lines, file statuses, the graph's lines and the count ahead on Push in colours
built on blue and orange instead of green and red, so they stay distinct with the common
kinds of colour blindness. The theme changes at once in every
window.

![The Edit menu](screenshots/menu-edit.png)

![The Settings window](screenshots/settings.png)

**Settings.** **Edit → Settings…** (Ctrl+,) opens the Settings window, which has a page
for each group of settings. A change takes effect at once, in every window, and nothing
needs a restart.

- **Appearance:** the theme and colour-blind colours, as in the View menu, and the
  **Monospace font** and **Monospace font size** used by diffs and commit hashes.
- **Diff:** how long a stretch of unchanged lines must be before it can be folded, how
  many lines are kept next to a change, whether stretches are folded when a whole file
  opens, the **Tab width**, the length above which RZGit asks before showing a diff, the
  **Context lines above and below a change** (3 by default), and whether to **Colour code
  by its language** (on by default).
- **History:** the **Date format**, which is either the ISO format with or without
  seconds, or your locale's short format. It applies to the dates in History, Commit
  Details and the Stashes panel's tooltips, which are all in your local time.
- **Tools:** the **Terminal command** that Open Terminal starts, and the **VS Code
  command** that Open with VS Code starts (`code` when empty; for example `codium`, or
  `flatpak run com.visualstudio.code`). **VS Code extension: Install…** installs the
  RZGit extension that Go to Definition in VS Code uses.

**Restore Defaults** at the bottom resets either every setting or only the settings of the
page you are looking at.

The View menu's options, such as Side by Side Diff and Show Files as Tree, are not in the
Settings window. They belong to each window while it is open, and they are saved when the
window closes.

## Keyboard shortcuts

Shortcuts that work in "the whole window" work wherever the focus is. The others work
when the focus is in the panel or field named.

| Shortcut | What it does | Where it works |
|---|---|---|
| `Ctrl+O` | Opens a repository in this window. | The whole window |
| `Ctrl+Shift+O` | Opens a repository in a new window. | The whole window |
| `F5` | Reads the repository again. | The whole window |
| `Ctrl+,` | Opens the Settings window. | The whole window |
| `Ctrl+Q` | Closes every window and quits. | The whole window |
| `Ctrl+S` | Stages the selected files. | The whole window |
| `Ctrl+U` | Unstages the selected files. | The whole window |
| `Ctrl+Backspace` | Discards the unstaged changes of the selected files, after asking. | The whole window |
| `Ctrl+Shift+S` | Stages every change. | The whole window |
| `Ctrl+Shift+U` | Unstages every change. | The whole window |
| `Ctrl+Enter` | Commits the staged changes with the Commit panel's message. | The whole window |
| `Ctrl+Shift+W` | Shows the Worktrees panel. | The whole window |
| `Ctrl+Shift+PgUp` | Moves the current tab one place to the left. | A tab group |
| `Ctrl+Shift+PgDown` | Moves the current tab one place to the right. | A tab group |
| `Enter` | Moves the selected files to the other list; opens the selected commit or stash in a window of its own; opens the selected worktree in a window of its own; moves from the commit summary to the description; goes to the next match; switches to the only branch left in the filter. | Unstaged Files and Staged Files; History and Stashes; Worktrees; the Commit panel; the find bar of the Diff panel and History; the branch button's list |
| `Shift+Enter` | Goes to the previous match. | The find bar of the Diff panel and History |
| `Ctrl+F` | Opens the find bar. | The Diff panel; History |
| `F3` | Goes to the next match. | The Diff panel; History |
| `Shift+F3` | Goes to the previous match. | The Diff panel; History |
| `F7` | Goes to the Diff panel's next block of changed lines. | The whole window |
| `Shift+F7` | Goes to the Diff panel's previous block of changed lines. | The whole window |
| `F12` | Goes to the definition of the name at the text cursor, in VS Code. | The Diff panel |
| `Esc` | Closes the find bar, or clears the selection in the diff. | The Diff panel; History |
| `Ctrl+A` | Selects all the text of the diff (of one side, side by side), or of a message. | The Diff panel; Commit Details |
| `Ctrl+C` | Copies the selected text. In a diff, it copies only the code. | The Diff panel; Commit Details |
| `Ctrl+Shift+C` | Copies the selected lines as a patch. | The Diff panel |
| `Ctrl+Home` | Goes to the top of the list. | History |
