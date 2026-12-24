# Backbeat

Advanced chart library manager, bulk edit Clone Hero charts (`.chart` and `.mid`) and their `song.ini` files, view detailed statistics of each chart, and catch and automatically fix errors.
It uses [chartography](https://pypi.org/project/chartography/) to read, check and edit
songs.

<img width="2560" height="1359" alt="image" src="https://github.com/user-attachments/assets/8e5ae9a7-2b4d-4d1b-9f80-720023958eff" />

<img width="2554" height="1357" alt="image" src="https://github.com/user-attachments/assets/1d4ec452-8c9e-44e3-9846-7a0da312c3e1" />
<img width="1245" height="787" alt="image" src="https://github.com/user-attachments/assets/2e6758eb-7f9c-424b-8017-b17622320335" />
<img width="943" height="731" alt="image" src="https://github.com/user-attachments/assets/cbd2f38b-323c-4400-983c-271fa4995e88" />
<img width="944" height="730" alt="image" src="https://github.com/user-attachments/assets/39982e1f-ee36-49eb-a33f-6186067f6c2f" />
<img width="943" height="1058" alt="image" src="https://github.com/user-attachments/assets/98a1c262-0f2b-4b5b-abb8-951a15bca5a2" />
<img width="1419" height="1091" alt="image" src="https://github.com/user-attachments/assets/0b56d30e-a5b2-4269-81d8-2cf89d9fb4f2" />

## Run

```
uv run backbeat                 # opens the last folder used
uv run backbeat "D:/My pack"    # or a folder of your choice
```

uv installs chartography from PyPI (`chartography[viz]>=0.1.2`). To try changes to a local
copy of chartography first, run `uv pip install -e ../chartography`; the next `uv sync`
puts the PyPI version back.

## Use

- **Open a folder** with Ctrl+O, or drag it onto the window. Every song below it is
  listed. Instruments fill in while the notes are read, as do each instrument's Expert
  note count and peak NPS, in columns such as Guitar notes and Drums NPS. Vocals and
  Harmonies have them too; harmonies count their busiest part, as the parts are sung
  together. Those are hidden at first: right-click a header to show them.
- **Charted difficulties**: a column for each instrument, such as Guitar diffs, shows
  four badges, E M H X for Easy, Medium, Hard and Expert. A charted difficulty is filled in
  its colour, and a missing one is a faint outline; the cell is blank if the instrument is
  not charted at all. Hover for the list. Sorting puts songs with the most difficulties
  first. Hidden at first: right-click a header to show them.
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
- **Late preview**: a `preview_start_time` less than 30 seconds before the end of the
  song is a warning, because the preview in game ends early. Songs 30 seconds long or
  less are not flagged. The time and the severity are under Edit ▸ Settings ▸ Checks.
- **Audio formats**: an audio file that is not Opus or Ogg Vorbis is a warning, one issue
  per file, so each can be ignored apart. The format is read from the file itself, so an
  `.ogg` file holding Opus counts as Opus. Which formats are allowed, and the severity, are
  under Edit ▸ Settings ▸ Checks. Songs ▸ Convert audio can convert the others.
- **Required fields**: choose under Edit ▸ Settings ▸ Required fields which `song.ini`
  fields every song must have, and whether a missing or blank one is an error or a
  warning. Any other key can be added there too. Nothing is required until you choose.
  Each missing field is its own issue, so one can be ignored and not the others.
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
  - Check explicit lyrics: staged, so you can review it. The list of slurs is part of
    chartography, so no internet connection is needed.
  - Check for mistakes: shows the problems Bridge's chart checker would find.
  - Rescan selected songs (Shift+F5): reads them again after a change outside Backbeat,
    and checks them and works out their star power again, skipping the saved results.
    Staged edits are kept. The Check for mistakes window has the same as a Rescan button
    at the bottom left, for the songs selected in it, or every song listed. It shows
    their problems again as soon as they are checked.
  - Resize images: album art to 512x512, backgrounds to 720p, 1080p or 1440p.
  - Replace album art or background.
  - Convert audio: every audio file of the selected songs, preview and crowd too, to Opus
    (48,000 Hz, 80 kbps by default, complexity 10) or Ogg Vorbis (quality 0 to 10, 10 by
    default, at the file's own sample rate). Each file is decoded once, resampled once only
    if Opus needs it, and encoded once, so as little quality as possible is lost, and a
    long album is never held in memory whole. Files already in the chosen codec are left
    alone, and so are other lossy files, such as MP3, unless you tick the box to convert
    them too. Nothing moves in time, so charts stay in sync. A new name, such as
    `song.wav` to `song.opus`, replaces the old file. Originals are kept in the backup, and
    File ▸ Revert changes puts them back.
  - Clear audio metadata: removes tags and pictures from every audio file of the selected
    songs. Nothing is decoded or encoded: the audio's bytes are copied exactly, so no
    quality is lost. Ogg Vorbis and Opus lose every comment, pictures included, and keep
    only the encoder's name, which the format needs. MP3 loses its ID3v1, ID3v2, APE and
    Lyrics3 tags, WAV its tag chunks (LIST INFO, id3, bext and the like), and FLAC its
    Vorbis comments and pictures. A file in a layout Backbeat does not understand is left
    alone, and the review says why. Originals are kept in the backup.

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

File ▸ Clean up backup folder… deletes every backup to free disk space. It shows how much
they take up and asks first, because saves made before then can no longer be reverted.
Anything else in the folder is left alone.

Only edit charts you are preparing for release. Games treat an edited copy of a released
chart as a different song, with its own leaderboard.

## Licence

MIT, for Backbeat's own code: see [LICENSE](LICENSE). The images below belong to others
and are not covered by it.

## Credits

- The bass drum icon (`src/backbeat/icons/backbeat.png`) is by Magnific.
- The difficulty icons (`src/backbeat/icons/difficulty/`) are from Clone Hero, and belong
  to Clone Hero's makers.

Help ▸ About Backbeat credits both.

### chartography

[chartography](https://pypi.org/project/chartography/) (MIT licence), also by Bryan
Burrowes, reads, checks and edits the songs. It draws on:

- [scan-chart](https://github.com/Geomitron/scan-chart) by Geomitron (MIT licence), the
  library behind [Bridge](https://github.com/Geomitron/Bridge). chartography's mistake
  checks are ports of its checks, so Backbeat's results match Bridge's, and its chart
  readers follow scan-chart's rules, which match Clone Hero's.
- [profanity-list](https://github.com/dsojevic/profanity-list) by David Sojevic (MIT
  licence), the list of slurs behind Check explicit lyrics. It is included in chartography,
  masked so its words are not readable in its files, so nothing is downloaded.
- [GuitarGame_ChartFormats](https://github.com/TheNathannator/GuitarGame_ChartFormats) by
  TheNathannator, for documenting the file formats.
- [CHOpt](https://github.com/GenericMadScientist/CHOpt) by GenericMadScientist, for showing
  how Clone Hero scores and star power work. No code is copied from it.

chartography's `THIRD_PARTY_NOTICES.md` has the full licence notices.

### Libraries

Backbeat is built with these. The portable copy includes them, and a `licenses` folder
with each one's licence, and an index.

| Library | Used for | Licence |
|---|---|---|
| [Qt](https://www.qt.io/) via [PySide6](https://pypi.org/project/PySide6-Essentials/) | The interface | LGPL-3.0 |
| [NumPy](https://numpy.org/), with OpenBLAS | Mixing audio | BSD-3-Clause |
| [soundfile](https://pypi.org/project/soundfile/), with [libsndfile](https://libsndfile.github.io/libsndfile/) | Reading audio | BSD-3-Clause; libsndfile LGPL-2.1 |
| [sounddevice](https://pypi.org/project/sounddevice/), with [PortAudio](https://www.portaudio.com/) | Playing audio | MIT; PortAudio MIT |
| [Pillow](https://python-pillow.org/) | Resizing images and drawing star power paths | MIT-CMU |
| [cffi](https://pypi.org/project/cffi/) and [pycparser](https://pypi.org/project/pycparser/) | Reaching libsndfile and PortAudio | MIT-0; BSD-3-Clause |
| [Python](https://www.python.org/) | Running it all | PSF License |

Qt and libsndfile are LGPL. The portable copy keeps them as separate libraries in its
`_internal` folder, so they can be replaced with other builds, as the LGPL requires.


## Develop

```
uv run pytest        # set QT_QPA_PLATFORM=offscreen to keep windows hidden
uv run mypy
uv run ruff check
uv run ruff format
```

`jobs.py` holds the work done in other processes and does not import Qt. `songs.py`
and `fields.py` do not import Qt either. The rest is the interface.

## Build a portable copy

```
uv run python packaging/build.py --check "path/to/a few songs"
```

This makes `dist/Backbeat`, a folder that runs without Python or an installer, and
`dist/Backbeat-<version>-windows-amd64.zip` to share. It is built for the system it runs
on, so build on Windows for Windows and on a Mac for macOS.

`--check` runs the built program on a folder of songs with `--self-test`. That opens the
folder, waits for the checks and multipliers that run in other processes, loads the
icons and the audio libraries without playing anything, and writes a report. Nothing is
packaged unless every part worked. Leave `--check` out to build without testing.

The copy is portable: a `portable.txt` beside `Backbeat.exe` makes it keep its settings
(`settings.ini`), backups, multiplier cache and ignored issues in a `data` folder beside
it, instead of the registry and `%LOCALAPPDATA%\Backbeat`. Deleting `portable.txt`
switches back to the usual places. To try portable mode from source, set
`BACKBEAT_PORTABLE` to a folder. Backbeat never needs the internet: the list of slurs for
marking explicit lyrics is included in chartography (from 0.1.1). The self-test fails a
build made with an older chartography, which downloaded it.
