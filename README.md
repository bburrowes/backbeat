# Backbeat

View and bulk edit Clone Hero charts (`.chart` and `.mid`) and their `song.ini` files.
It uses [chartography](https://pypi.org/project/chartography/) to read, check and edit
songs.

## Run

```
uv run backbeat                 # opens the last folder used
uv run backbeat "D:/My pack"    # or a folder of your choice
```

uv installs chartography from PyPI (`chartography[viz]>=0.1.0`). To try changes to a local
copy of chartography first, run `uv pip install -e ../chartography`; the next `uv sync`
puts the PyPI version back.

## Use

- **Open a folder** with Ctrl+O, or drag it onto the window. Every song below it is
  listed. Instruments fill in while the notes are read, as do each instrument's Expert
  note count and peak NPS, in columns such as Guitar notes and Drums NPS. Those are
  hidden at first: right-click a header to show them.
- **Star power**: every song's average SP multiplier, for every instrument and
  difficulty, is worked out in the background after a scan. Selected songs go first.
  Expert's appear in the Guitar SP, Bass SP and Drums SP columns; others are in the
  column menu, and every track's is in the panel. Results are saved in
  `%LOCALAPPDATA%\Backbeat\multipliers.sqlite3`, and only songs whose chart, or
  `song.ini` settings that affect scoring, changed are worked out again.
  An Expert multiplier below 4.1x or above 5.6x is a warning. It shows in the ⚠️ column
  and in Check for mistakes, and cannot be fixed by Backbeat. The range, and whether
  it is an error, a warning, info or off, are under Edit ▸ Settings ▸ Checks.
- **Song length**: a `song_length` more than a second away from how long the longest
  audio file lasts is an error. The allowed difference and the severity are under
  Edit ▸ Settings ▸ Checks. Editing `song_length` clears it at once, before saving.
  Fix problems sets it to exactly how long the audio lasts. It also renames audio that
  is not named after a part: `Song.OGG` to `song.ogg`, or to `song` if it is a song's
  only audio.
- **Ignoring issues**: in Check for mistakes, right-click an issue and choose Ignore this
  issue, for one that will stay as it is. It stops counting for that song only, so a
  song whose issues are all ignored shows no ❌ or ⚠️. Ignored issues stay listed,
  greyed out, and right-clicking one gives Stop ignoring. They are kept in
  `%LOCALAPPDATA%\Backbeat\ignored.json`.
- **Checks that are not Bridge's**, chartography's own (such as backgrounds of the wrong
  size, or unknown notes found while reading), can each be made an error, a warning or
  info, or turned off, on the same tab. Bridge's own checks always keep Bridge's
  severity, so results match Bridge. Changes apply at once, without checking again.
- **Statistics**, a button in the panel, shows everything chartography knows about a
  song: tempo, time signatures, events, lyrics and vocals, and for each track its
  notes, lanes or pads, modifiers, phrases, scoring, notes per section and a graph of
  note density. Copy puts what is shown on the clipboard as text.
- **Select** with click, Shift+click, Ctrl+click, Shift+arrows, or Ctrl+A for every
  song shown. The search box (Ctrl+F) narrows the list. Hidden songs are never edited.
- **Sort** by clicking a column header. Numbers sort as numbers, and blanks go last.
  A third click, or View ▸ Sort by folder order, goes back to the order of the folders.
  Right-click a header to show or hide columns.
- **Edit** in the panel on the right. It shows every `song.ini` field of the selected
  songs. Where they differ, a field shows "Multiple values". Typing there sets the value
  for every selected song. ✕ removes the key. "Add field…" adds any other key. Escape
  puts back a value you are typing. Double-click or F2 on a cell edits that one song.
  Type `=` and another field's key, such as `=album_track` in Playlist track, to copy
  each song's own value of that field. Songs without it are left alone, and the status
  bar says which. Start with `==` for a value that really begins with `=`.
  Typing `=` opens a list of fields, which narrows as you type. Up and down move
  through it, Tab completes the chosen field, and Enter completes it and applies it.
- **Listen** with the player under the album art. It plays every audio stem of the
  song mixed together, leaving out `preview` and `crowd`. Click or drag the bar to seek.
  It plays through Windows' default output; choose another under View ▸ Audio output.
  ⏱ beside Preview start sets it to where the player's playhead is.
- **Worked-out values**: ⌀ beside Band sets each selected song's `diff_band` to the
  average of that song's other `diff_*` ratings, rounded, leaving out -1. ♪ beside Song
  length sets each selected song's `song_length` to exactly how long its longest audio
  file lasts. Songs that cannot be worked out are left alone, and the status bar says
  which.
- **Edits are staged.** Changed cells are highlighted until saved. Ctrl+Z and Ctrl+Y
  undo and redo. Edit ▸ Discard edits drops them for the selected songs, and Edit ▸
  Discard all edits drops every one, in every song. Both can be undone.
- **Save** with Ctrl+S. You first see every change for every song, then a confirmation.
  Originals are copied to `%LOCALAPPDATA%\Backbeat\backups\<date and time>`, which you
  can change under File. A song without `song.ini` gets one, started from the chart.
- **Songs menu**, also on right-click:
  - Mark explicit lyrics: staged, so you can review it. A list of slurs is downloaded
    the first time.
  - Check for mistakes: shows the problems Bridge's chart checker would find.
  - Resize images: album art to 512x512, backgrounds to 720p, 1080p or 1440p.
  - Replace album art or background.

- **Fix problems**: in the Check for mistakes window, select problems (or whole songs),
  right-click and choose Fix. Edit ▸ Settings chooses how each kind of mistake is fixed,
  or whether it's left alone. Mistakes with one obvious fix are fixed by default; the
  others are left alone until you choose a fix.

Anything that Ctrl+Z cannot undo asks for confirmation first, and Cancel is the default.
That covers saving, changing images, fixing problems, and dropping unsaved edits when you
quit or open another folder. Files are written as soon as you confirm. To undo a save,
image change or fix, use File ▸ Revert changes…, which puts the files back from the
backup. It leaves alone any file that has changed since. Unsaved edits that you drop
have no backup.

Only edit charts you are preparing for release. Games treat an edited copy of a released
chart as a different song, with its own leaderboard.

## Credits

The bass drum icon (`src/backbeat/icons/backbeat.png`) is by Magnific. Help ▸ About
Backbeat credits it too.

The following sources were used in the development of [chartography](https://github.com/bburrowes/chartography), the package that powers the backend of Backbeat.
- [scan-chart](https://github.com/Geomitron/scan-chart) by Geomitron (MIT licence), the
  library behind [Bridge](https://github.com/Geomitron/Bridge). `validate()` and
  `validate_folder()` are ports of its checks, and the chart readers follow its rules, which match Clone Hero's.
- [GuitarGame_ChartFormats](https://github.com/TheNathannator/GuitarGame_ChartFormats) by
  TheNathannator, for documenting the file formats.
- [profanity-list](https://github.com/dsojevic/profanity-list) by David Sojevic (MIT licence),
  for the list of slurs that `mark_explicit` downloads.
- [CHOpt](https://github.com/GenericMadScientist/CHOpt) by GenericMadScientist, for showing
  how Clone Hero scores and star power work. No code is copied from it.


## Develop

```
uv run pytest        # set QT_QPA_PLATFORM=offscreen to keep windows hidden
uv run mypy
uv run ruff check
uv run ruff format
```

`jobs.py` holds the work done in other processes and does not import Qt. `songs.py`
and `fields.py` do not import Qt either. The rest is the interface.
