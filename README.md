# Backbeat

View and bulk edit Clone Hero charts (`.chart` and `.mid`) and their `song.ini` files.
It uses [chartography](../chartography) to read, check and edit songs.

## Run

```
uv run backbeat                 # opens the last folder used
uv run backbeat "D:/My pack"    # or a folder of your choice
```

uv installs chartography from `../chartography`, as an editable install, so there is no
separate build step.

## Use

- **Open a folder** with Ctrl+O, or drag it onto the window. Every song below it is
  listed. Instruments, note counts and peak NPS fill in while the notes are read.
- **Select** with click, Shift+click, Ctrl+click, Shift+arrows, or Ctrl+A for every
  song shown. The search box (Ctrl+F) narrows the list. Hidden songs are never edited.
- **Sort** by clicking a column header. Numbers sort as numbers, and blanks go last.
  Right-click a header to show or hide columns.
- **Edit** in the panel on the right. It shows every `song.ini` field of the selected
  songs. Where they differ, a field shows "Multiple values". Typing there sets the value
  for every selected song. ✕ removes the key. "Add field…" adds any other key. Escape
  puts back a value you are typing. Double-click or F2 on a cell edits that one song.
- **Edits are staged.** Changed cells are highlighted until saved. Ctrl+Z and Ctrl+Y
  undo and redo. Edit ▸ Discard edits drops them for the selected songs.
- **Save** with Ctrl+S. You first see every change for every song, then a confirmation.
  Originals are copied to `%LOCALAPPDATA%\Backbeat\backups\<date and time>`, which you
  can change under File. A song without `song.ini` gets one, started from the chart.
- **Songs menu**, also on right-click:
  - Mark explicit lyrics: staged, so you can review it. A list of slurs is downloaded
    the first time.
  - Check for mistakes: shows the problems Bridge's chart checker would find.
  - Resize images: album art to 512x512, backgrounds to 720p, 1080p or 1440p.
  - Replace album art or background.

Anything that cannot be undone in Backbeat asks for confirmation first, and Cancel is
the default. That covers saving, changing images, and dropping unsaved edits when you
quit or open another folder. Changes to images are written as soon as you confirm;
to undo them, restore the files from the backup folder.

Only edit charts you are preparing for release. Games treat an edited copy of a released
chart as a different song, with its own leaderboard.

## Develop

```
uv run pytest        # set QT_QPA_PLATFORM=offscreen to keep windows hidden
uv run mypy
uv run ruff check
uv run ruff format
```

`jobs.py` holds the work done in other processes and does not import Qt. `songs.py`
and `fields.py` do not import Qt either. The rest is the interface.
