<p><img src="docs/images/logo/lockup-dark.svg" alt="bdmvkit" height="56"></p>

# bdmvkit

**Blu-ray (BDMV) authoring in pure Python.** bdmvkit writes the files a
Blu-ray player navigates by:

* playlists with chapter marks (`.mpls`);
* clip information with the entry-point map players seek with (`.clpi`);
* `index.bdmv` and `MovieObject.bdmv` with HDMV navigation commands;
* menus: Interactive Graphics streams with buttons, the arrow keys between
  them and the commands they run;
* PGS subtitle streams (`.sup`).

It also encodes the clips with ffmpeg and x264, using the Blu-ray settings.
There are no dependencies beyond the standard library, and ffmpeg is needed
only to encode.

日本語の説明は [README.ja.md](README.ja.md) にあります。

**Status: 1.0.** Titles with chapters, sound and subtitle tracks;
playlists (in order, at random or shuffled) and play all; menus whose
buttons start titles, chapters, playlists and other menus, switch sound and
subtitle tracks, or open a menu on a chosen button; loop counts, end-action
overrides, link transitions, remote keys a title turns off, and 720p. This
navigation is the one [oncemore](https://github.com/kajisho5/oncemore)
writes, byte for byte. 0.4 adds pop-up menus over a playing title, 0.5
menus with motion or music, 0.6 button streams for 720p menus, 0.7 DTS-HD
sound tracks, 0.8 bit-rate plans for proceedings discs, 0.9 menus with a
video or music that play once and hold their last picture, 0.10 tracks of
forced subtitles, 0.11 titles with up to 32 sound tracks. 0.11.1 stops on
bad input with a `BdmvError` that says what is wrong, where 0.11 failed with
a raw Python error (what is refused: below); 0.11.2 refuses a still menu's
picture that ffmpeg cannot decode, where 0.11.1 kept ffmpeg running for
ever; 0.11.3 refuses a `disc.json` value of the wrong JSON type with a
`BdmvError` that names it, and a title there may name its track of forced
subtitles (`"forced_subtitle"`). 0.12 adds titles with angles: other
views of the same scene, switched with the remote's Angle key (with a
break, not seamlessly: see below). 0.13 ends every clip on the disc on a
whole aligned unit, as the format asks, and adds a title's tail: a clip
played after it where a menu or a stop follows (both below). 0.14 lets a
title have a kind of picture and a transport rate of its own (1080p at 59.94
for players of AVCHD Progressive), and writes discs of 2160 lines: the
folder of an Ultra HD Blu-ray, with HEVC clips in SDR or HDR10. It also
makes titles of clips that are on a disc already, used as they are, cuts a
part out of such a clip without encoding, and moves the times of a subtitle
track (all below).

## Why

Open-source Blu-ray tools mux streams into a BDMV folder (tsMuxer, for one),
but they stop short of the navigation layer: menus, movie objects, playlists
and commands. bdmvkit writes that layer itself, and is tested by playing
every disc back with libbluray.

## Install

```sh
pip install bdmvkit
```

A release is made by the version: when the version in `pyproject.toml`
(and `bdmvkit/__init__.py`) reaches `main` without a tag of its own,
`.github/workflows/release.yml` runs the tests, builds the package, makes
the GitHub release with its tag and publishes to PyPI (trusted publishing,
environment `pypi`). Merging the version bump is all it takes.

## Versions

1.0.0 is 0.14.0 with another number: [oncemore](https://github.com/kajisho5/oncemore)
makes its Blu-rays with it, and the Python package and the Rust crate write the
same bytes. It covers what this README describes: the functions, the command
line and `contract/contract.json`. From here on the first number goes up when a
change breaks a caller of these, or when the same input gives other bytes and no
fault was the reason.

## Use

```python
from bdmvkit import Disc
from bdmvkit.encode import encode_clip

encode_clip("feature.mov", "feature.m2ts", chapters=[0, 300, 600])   # key frames at the chapters
encode_clip("extras.mp4", "extras.m2ts", fps=(25, 1))

disc = Disc()
disc.add_title("feature.m2ts", chapters=[0, 300, 600], audio=[("ac3", 2, "en")])
disc.add_title("extras.m2ts", fps=(25, 1))
disc.write("out")                       # out/BDMV/...
```

A clip can carry several sound tracks, each from the video itself or from
another file; track k is the title's audio track k (silence when a file has
no sound, and sound shorter than the picture is made up with silence):

```python
from bdmvkit.encode import AudioTrack

encode_clip("feature.mov", "feature.m2ts", audio=[
    AudioTrack(),                                   # the video's own sound, AC-3
    AudioTrack("commentary.wav", "lpcm"),           # another file, LPCM
    AudioTrack("feature.mov", "ac3", 6, stream=1),  # its second sound stream, 5.1
])
disc.add_title("feature.m2ts", audio=[("ac3", 2, "en"), ("lpcm", 2, "en"), ("ac3", 6, "ja")])
```

`Disc.write` checks that every track a title declares is in its clip.

DTS copied with its extensions is declared as what it is: `"dtshd"` (DTS-HD
High Resolution Audio) or `"dtshd_ma"` (DTS-HD Master Audio), with its
sampling rate when it is above 48 kHz (`("dtshd_ma", 8, "en", 96000)`;
LPCM may run at 96 or 192 kHz too). ffmpeg marks a DTS stream in the clip by
its channels, not by its extensions, so `Disc.write` marks each DTS track
with the type the title declares, in the copy it puts on the disc:

```python
encode_clip("feature.mkv", "feature.m2ts", audio=[AudioTrack("feature.mkv", "copy", 8)])
disc.add_title("feature.m2ts", audio=[("dtshd_ma", 8, "en")])
```

A title can have angles: more clips of the same scene, which the viewer
switches between with the remote's Angle key. The title's clip is angle 1.
Encode each angle as the title is (the same sound and subtitle tracks,
frame rate and chapter key frames) and as long: its pictures must start
and end where angle 1's do.

```python
for name in ("stage", "left", "right"):
    encode_clip(f"{name}.mov", f"{name}.m2ts", chapters=[0, 300])
disc.add_title("stage.m2ts", chapters=[0, 300], angles=["left.m2ts", "right.m2ts"])
```

In `disc.json`, a title's `"angles": ["left.m2ts", "right.m2ts"]`. A
playlist or play all that plays the title plays its angles too. A title
with angles cannot have a pop-up menu (its buttons would be in angle 1's
clip alone).

A title of a `Program` (what `bdmvkit.nav.write_program` writes) can have a
tail: `Title(..., tail="black.m2ts")`, a clip that plays after it where a
menu or a stop follows, and not between two titles. It is for a few seconds
of black and silence. A set-top player was seen to go on to the menu with
the end of a long title not shown; a player that goes on as soon as it has
read the last clip leaves out the tail then, and not the title's end. Encode
the tail with the title's frame rate and as many sound tracks, in the same
languages (`tail_audio` where they are coded otherwise, AC-3 after a DTS-HD
title): the player keeps the number of the track a viewer chose. Titles may
share one clip, which is on the disc once. A tail is not a chapter, a
slideshow (`hold`) has none, and `bdmvkit.nav.tailed(program)` lists the
titles whose tail the disc plays, before any clip exists.

A title of a `Program` can also have a kind of picture of its own, and a
transport rate of its own, as its clip information, its playlist and its
clip's last packets then say:

```python
from bdmvkit.nav import write_program
from bdmvkit.program import Button, Menu, Program, Title

write_program(Program([
    Title("1", "camera.m2ts", fps=(60000, 1001), video="1080p", ts_rate=28_000_000 // 8),
    Title("2", "film.m2ts")]), "out")
```

`video="1080p"` is 1080 lines progressive at 23.976, 50 or 59.94 (25 and 29.97
go on at twice their rate), for an AVCHD disc and its players: AVCHD 2.0 of
2011 has 1080 lines at 50 and 59.94 frames a second at up to 28 Mbit/s
([AVCHD](https://en.wikipedia.org/wiki/AVCHD), AVCHD Progressive), and the
BD-ROM format has 1080p at 23.976 and 24 only (Blu-ray Disc Association, White
Paper 2.B, March 2005, 3.3). A menu or a transition is 1080 lines at 23.976,
25 or 29.97 all the same, and takes the first title's rate unless it is told:
after a first title of 1080p at 50 or 59.94, give the `Menu` its `fps`, or the
`Program` one for all of them (a disc without it is refused). `ts_rate` is in
bytes a second, 6,000,000 (48 Mbit/s) unless given and at the most; a title's
angles and tail have the title's picture and rate. The clips are H.264, as you
encoded them: bdmvkit does not look whether they are what the title says.

A `Program` with `video="2160"` is an **Ultra HD Blu-ray** folder:

```python
write_program(Program(
    [Title("1", "film.m2ts", dynamic_range="hdr10", end="menu:main"),
     Title("2", "extra.m2ts", fps=(60000, 1001))],
    menus=[Menu("main", "menu.m2ts", [Button("play", "title:1"), Button("extra", "title:2")],
                fps=(24000, 1001))],
    first_play="menu:main", video="2160"), "out")
```

Its files are version 0300, and its clips HEVC (stream type 0x24; another is
refused) of 3840 x 2160 at 23.976, 24, 25, 50 or 59.94, with 29.97 going on at
59.94 (why: "How the disc is laid out", below). `dynamic_range` of a title or
a menu is `"sdr"` or `"hdr10"`, and `color_space` of a title `"bt709"` or
`"bt2020"` where SDR is not in BT.709 (HDR10 is in BT.2020). A link transition
has the range of the menu whose button plays it. The index names the range of
what the disc plays first. The transport rate is 63.45 Mbit/s unless a title
says its own `ts_rate`. The buttons of a menu and the subtitles are placed on
1920 x 1080 (`formats.graphics_size("2160")`), as on a Blu-ray disc. bdmvkit's
own encoder makes H.264 alone, so the clips are for you to encode, and a
`disc.json` cannot ask for such a disc. Nor can it say what else a `Program`
alone has: a title's `video`, `ts_rate`, `dynamic_range`, `color_space`,
`ready`, `tail` and `hold`, a menu's `dynamic_range` and link transitions. It
is refused with the key's name, and not built without it.

A title of a `Program` can be made of clips that are on an unencrypted disc
already, used **as they are**: `Title.ready`, a list of `ReadyPiece`s, one
play item each. Nothing of the clip changes, not a byte, and its clip
information is written byte for byte.

```python
from bdmvkit.clip import read_clpi
from bdmvkit.cut import cut_clip
from bdmvkit.nav import write_program
from bdmvkit.program import Audio, Program, ReadyPiece, Title

with open("disc/BDMV/CLIPINF/00004.clpi", "rb") as f:
    clpi = f.read()
info = read_clpi(clpi)                                   # its streams, times and key frames
video, english, japanese = info.streams
part = cut_clip("disc/BDMV/STREAM/00004.m2ts", clpi,
                info.start + 45000 * 60, info.start + 45000 * 90, "part.m2ts")   # 1:00 to 1:30
write_program(Program([
    Title("1", None, chapters=[0, 600], audio=[Audio(0x81)],
          ready=[ReadyPiece("disc/BDMV/STREAM/00004.m2ts", clpi, [video, japanese], info.start, info.end)]),
    Title("2", None, audio=[Audio(0x81)],
          ready=[ReadyPiece("part.m2ts", part.clpi, [video, english.with_lang("eng")],
                            info.start + 45000 * 60, info.start + 45000 * 90)])]), "out")
```

The disc the clips come from stays as it is: `write_program` copies them.
It moves the clips you encoded for the disc, out of their folder into the new
one, unless it is given `move=False`; with `move=True` it moves these too,
which is for clips that are copies already. `"out"` must be another folder
than the one a clip comes from: a disc whose own clips would be written over
a clip before it is read is refused.

`streams` are the clip's video and the sound and subtitle tracks the title
has, in the order a viewer steps through them; what is not listed stays in
the clip, and no player shows it. A `StreamEntry` is a PID and the 5 bytes a
playlist says of the stream; `with_lang` gives it another language. `first`
and `end` are a play item's IN and OUT, 45 kHz on the clip's own time line.
`audio` and `subtitles` of the title say which track is the default or
forced, one for each that is listed. Chapters are seconds from the title's
start over all its pieces, and land on key frames or where a piece starts;
one past the title's end is on its last key frame, as in any title. A
piece's `connection` is 1, or 5 or 6 where the clips were joined seamlessly
on their disc and follow each other here too; what such clips must fulfil is
not checked, and no public description found names these numbers (JP 4228767
B2, [0199], says only that the field `connection_condition` tells whether two
play items play on without a seam), so hand on the one their disc has. A clip
that several pieces play is on the disc once. The title may have a tail and
keys turned off, and menus and playlists link to it as to any other; it has no
angles, no pop-up menu and no buttons. Encode the tail like the last clip:
its rate, its kind of picture, its dynamic range and its colour space are
taken to be that clip's, unless the title's `fps`, `video`, `dynamic_range`
or `color_space` say otherwise.
`nav.check_ready(piece, video)` says beforehand whether a clip can be used so.

`cut_clip` writes a part of a clip as a clip of its own, without encoding.
It starts at the key frame at or before the part's start and ends at the
first key frame at least a second after its end, so that sound that arrives
later than its pictures is there. The new clip keeps the old one's times: the
IN and OUT asked for stay the same numbers. In front stand the last program
tables before the part; packets that go on with something begun before it
are left out, what the end breaks off becomes null packets, and null packets
fill the last aligned unit. A subtitle that began before that key frame is
left out too, though it would still be on the screen there: a player that
jumps to the key frame does not show it either. To have it, start the part
before the subtitle does. The clip information is made anew: packet count,
one time sequence, and the entry-point map of the key frames that are left.
A cut over all of a clip is that clip, with its last unit filled.

`pgs.shift(data, by)` moves the times of a subtitle track (`.sup`) by `by`
ticks of 90 kHz: a track copied out of a clip starts where the clip does.
What would be shown before 0 is left out, but for the picture still shown at
0.

A menu is a picture and its buttons. Each button is a picture of how it
looks when selected (and, if given, when activated and before it is
selected), placed on the 1920 x 1080 menu, and a link:

```python
from bdmvkit import Disc, MenuButton

disc = Disc()
disc.add_title("feature.m2ts", chapters=[0, 300, 600], end="menu:main")
disc.add_menu("main", "menu.png", [
    MenuButton("play", 160, 700, "play-lit.png", "play-on.png", action="title:1"),
    MenuButton("scene2", 160, 800, "scene2-lit.png", action="chapter:1:2"),
])
disc.write("out")
```

A button's `action`, a title's `end` and the disc's first play are
actions: `title:<n>`, `chapter:<n>:<c>`, `playlist:<id>`, `playall`,
`menu:<id>` (or `menu:<id>:<button>`, that button selected), `lastmenu`,
`resume`, `audio:<n>`, `subtitle:<n>` or `subtitle:off`, and `stop`. The
arrow keys go to the nearest button that way unless a button's `nav` says
(`{"down": "scene2"}`). `bdmvkit.igs` makes the button stream on its own,
for other tools: `igs.ig_stream(buttons, frame_rate, size=(1280, 720))`
places the buttons on a 720p menu.

```python
disc = Disc(title_key="menu:main")
a = disc.add_title("feature.m2ts", chapters=[0, 300], audio=[("ac3", 6, "en"), ("ac3", 6, "ja")],
                   subtitles=["en", "ja"], default_subtitle=1, end="lastmenu")
n = disc.add_title("notice.m2ts", prohibit=["next", "fast_forward", "menu"], end="title:1")
disc.add_playlist("both", [n, (a, 2, None)], order="shuffle", end="menu:main")
disc.add_menu("main", "menu.png", [
    MenuButton("play", 160, 700, "play.png", action="title:2"),          # the notice first
    MenuButton("ja", 160, 800, "ja.png", action="title:1", audio=2, subtitle=0),
    MenuButton("both", 160, 900, "both.png", action="playlist:both"),
], loop=3, end="playall", seconds=10)
```

A menu's background may be a video, and a menu may have music. Such a menu
plays again when it ends, from `loop_point` (seconds) the second time
round; it lasts as long as its video, else its music, unless `seconds`
says:

```python
disc.add_menu("main", "loop.mp4", buttons, music="theme.wav", loop_point=2.0)
```

With `still=True` such a menu plays once and holds its last picture, its
buttons working, until the viewer presses one (its play item's still mode
is infinite; with `loop` it holds for the menu's length each time, then
goes on to `end`; in `disc.json`, `"still": true`). A still menu has no
loop point. A menu of a picture
alone is held anyway, with or without `still`.

```python
disc.add_menu("main", "intro.mp4", buttons, music="theme.wav", still=True)
```

There is no Return (Back) key setting. A DVD menu can name the menu that
key goes to; HDMV has nothing a disc can set for it. The remote keys a
Blu-ray title or menu can turn off (the UO mask table of a playlist, a play
item or a menu page) have no Return among them, and neither have the keys
libbluray takes from a player (`bd_vk_key_e` in its `keys.h`: the number
keys, Top Menu, Pop-up, the arrows, Enter and the colour keys). A menu
can have a button that goes back (`action="menu:main"`).

A title can have a pop-up menu: buttons over its picture, opened with the
remote's Pop-up Menu key. Their pictures are placed on the 1920 x 1080 frame
as a menu's are; a button that only switches the sound or subtitle track
closes the menu.

```python
disc.add_popup(a, [
    MenuButton("scenes", 160, 900, "scenes.png", "scenes-on.png", "scenes-off.png",
               action="menu:main"),
    MenuButton("ja", 560, 900, "ja.png", normal="ja-off.png", action="audio:2"),
])
```

Underneath, `bdmvkit.program` describes a disc made of encoded clips
(titles, playlists, menu clips that carry their buttons, transitions) and
`bdmvkit.nav.write_program` writes it; `nav.Navigation` gives the commands a
menu's buttons run, for tools that make their own IG streams.

```sh
bdmvkit encode feature.mov feature.m2ts --chapters 0,300,600
bdmvkit build disc.json out
bdmvkit plan sessions.txt --disc bd50 --duration 6:00:00   # bit rates for a day of sessions
bdmvkit contract --json      # machine-readable contract (AI Video Production OS registry)
```

`contract/contract.json` is that contract committed as a file (the `contract --json` output,
unchanged), so any release's contract is `git show vX.Y.Z:contract/contract.json`, with nothing
installed or run. Regenerate it with `python contract/generate.py` after a contract change or a
version bump; a unit test fails when it is stale.

`disc.json` looks like this:

```json
{"titles": [{"clip": "feature.m2ts", "fps": "24000/1001", "chapters": [0, 300, 600],
             "audio": [["ac3", 2, "en"]], "subtitles": ["ja"], "end": "menu:main"}],
 "menus": [{"id": "main", "background": "menu.png",
            "buttons": [{"id": "play", "x": 160, "y": 700, "selected": "play-lit.png",
                         "action": "title:1"}]}],
 "play_all": true}
```

`disc.json` takes what `Disc.add_title`, `add_playlist`, `add_menu` and
`add_popup` take (see `python -m bdmvkit -h`), "forced_subtitle" and
"angles" among a title's keys. Its values are checked for their JSON type before anything is
read: a value of the wrong type stops the build with a `BdmvError` that
names it (`the disc description: titles[0].chapters[1] must be a number,
not a string`). A key that is needed and missing is named too
(`bdmvkit: 'clip'`).

A proceedings disc (a conference or company event, 2 to 8 hours of
sessions on one disc) starts from a plan: `bdmvkit plan` reads a chapter
list, one `H:MM:SS Title` line per session (a YouTube chapter list, or
slide-sync-skill's `--chapters-out`) or JSON (`{"sessions": [{"title",
"start", "end", "floor"}], "duration"}`), and gives every session a title
(or, with `--mode chapters`, a chapter of one title), the video bit rate
each gets on a BD-25 or BD-50, its quality floor and whether it is above
it, and a menu entry from its session title:

```sh
bdmvkit plan sessions.txt --disc bd50 --duration 6:00:00 --floor 6M > plan.json
```

```python
from bdmvkit import plan_disc
from bdmvkit.plan import read_chapters

plan = plan_disc(read_chapters("sessions.txt", duration=6 * 3600), disc="bd50")
plan["all_above_floor"], plan["titles"][0]["video_bps"], plan["menu"][0]
# (True, 16457005, {'label': 'Opening remarks', 'action': 'title:1'})
encode_clip("session1.mp4", "session1.m2ts", bitrate=plan["titles"][0]["video_bps"])
```

A title below its floor is named in `warnings` (and on standard error;
the command exits 1), with how many discs the floors need and where to
split the sessions (`split_at_floor`). A session can carry a floor of its
own; it is met first and the others share the rest. How the numbers are
worked out, and where they come from: [docs/PLANNING.md](docs/PLANNING.md).
The plan does not cut the recording or draw the menu pictures.

How the disc is laid out:

* Frame rates are 23.976 (1080p), 25 and 29.97. The last two are coded as
  progressive frames in a 1080i stream, as the format asks. A program can
  also be 720p (23.976, 50, 59.94; 25 and 29.97 go on at twice their rate)
  or 2160p, and a title 1080p at 50 and 59.94 (both above); `encode_clip`
  makes 1080 clips. The Blu-ray Disc Association's public paper (White Paper
  Blu-ray Disc Format, General, 4th edition, 2015, 1.4.3) gives 3840 x 2160
  progressive at "up to 60" frames a second and lists no rates. No public
  specification says whether 29.97 and 30 are among them, and other sources
  differ, so such pictures go on a disc of 2160 lines at 59.94.
* The transport rate of a disc of 2160 lines, 63.45 Mbit/s, is for a disc
  read at 72 Mbit/s: the lowest rate that paper names for an Ultra HD Blu-ray
  of 50 GB, and the highest for a BD-RE of 25 and 50 GB (White Paper 1.A, 5th
  edition, 2018, 3.2). A ninth of it stays free. That share is bdmvkit's own
  choice; no public description gives one.
* A disc of 2160 lines is written from what is public: the values of
  libbluray's `bluray.h` and `clpi_data.h` (a format, a dynamic range, a
  colour space), and the places its public functions read them from, found
  by changing bits of folders bdmvkit wrote and asking `bd_read_clpi`,
  `bd_get_playlist_info` and `bd_get_disc_info`. What no public description
  explains is written 0: `cr_flag` and `hdr_plus_flag` of a video stream,
  `sdr_conversion_notification_flag` of a playlist. The clip type, the
  application type and the TS type `HDMV` stay as in version 0200. The
  folder has no keys (`AACS`), certificate or `BDSVM`: it is an unencrypted
  one. libbluray reads and plays it; no set-top player was tried, and
  whether one plays an unencrypted recorded disc of this kind is not known.
* A clip used as it is keeps all its clip information says, and the playlist
  lists the streams with the values of `bluray.h` (`bd_stream_type_e`): MPEG-1,
  MPEG-2, H.264, HEVC and VC-1 video, those below as sound, TrueHD, Dolby
  Digital Plus and MPEG sound, and PGS subtitles. Its clip information is
  read by the layout bdmvkit itself writes. In that of a part (`cut_clip`),
  what joins the clip with others is written 0 (`is_ATC_delta`), and there are
  no clip marks and no extension data.
* Sound is AC-3, LPCM, DTS, DTS-HD High Resolution Audio or DTS-HD Master
  Audio (a DTS-HD track above 48 kHz is marked as such over its 48 kHz core).
  A title has up to 32 sound tracks, the format's limit (a player numbers
  the one playing 1 to 32). With many tracks (more than about 13 sound
  tracks, or a few sound tracks and 16 or more subtitle tracks) the clip's
  program map table runs over several packets; bdmvkit reads and retypes it
  whole (0.10 read only its first packet).
* Subtitles are PGS streams muxed into the clip. `pgs.write_sup` makes them
  from pictures, and `encode_clip(..., sups=[...])` muxes them in.
  `pgs.write_sup(..., forced=True)` makes a track of forced subtitles: each
  composition object carries the forced flag (0x40; ffmpeg's PGS decoder
  reads the same bit, and its `forced_subs_only` option draws them alone),
  so a player shows them with subtitles off. `add_title(...,
  forced_subtitle=n)` names that track: when no track is the default, the
  title starts with it selected and not shown (Set Stream with the PG
  stream valid and the display flag off).
* First play and the Top Menu key open the first menu, or start title 1
  when there is none (`Disc(first_play=..., title_key=...)` choose).
* Each title, playlist, play all and menu is a Blu-ray title, in that
  order; random and shuffled playlists play a playlist file per item, picked
  with the player's random number command. The general registers 1 to 8
  hold the last menu, the button a link selects, a menu's loop count, an
  end-action override, a stream choice, and a random playlist's state
  (`nav.py`).
* A menu is an interactive title after the titles: its picture held as a
  still, with its buttons as an Interactive Graphics stream in its clip.
  The menus are encoded when the disc is written (ffmpeg).
* Every clip on the disc is a whole number of aligned units: 32 source
  packets, 6144 bytes, three sectors (the BDA's white paper on BD-ROM, 2.B,
  3.1). ffmpeg stops at its last packet, wherever that is, so
  `write_program` fills the last unit of the copy on the disc with null
  packets (PID 0x1FFF, as US 7,865,062 B2 says), each arriving one packet's
  time after the one before, and the clip information counts them. Without
  them libbluray, which reads by the unit, leaves out what is in the last
  one (0.12 and before).
* A title's tail is a play item of its own after the title's (or after the
  last title of a playlist or play all), without a chapter mark. Its clip
  comes after all the others, the angles' too, so a disc without tails keeps
  its clip numbers.
* A title with angles is one play item whose angle block names the clip of
  each angle after the first; each angle is a clip of its own, numbered
  after all the others (a disc without angles keeps its clip numbers), with
  its own clip information and entry-point map. The angle block's fields
  are those of the PlayItem() table in JP 4228767 B2 (Sony), which says
  that the item's own clip is the first angle; that table is a draft, so
  where the is_multi_angle flag sits (0x0010 of the 16 bits before
  ref_to_STC_id) and the 10 bytes of an angle's entry were found by reading
  playlists back with libbluray (`playlist.py`).
* Angles change with a break, not seamlessly. The angle block says so
  (`is_seamless_angle_change` 0), and a player changes angle by going on
  in the other angle's clip from its key frame at the time reached
  (libbluray: `bd_select_angle`, then `bd_seek_time`). A seamless change
  needs the angles cut into interleaved units laid on the disc one angle
  after the other, with the points where the angle may change marked in the
  entry-point maps. The public descriptions bdmvkit is written from (the
  patents above, US 7,720,355 B2) describe the idea but not the unit sizes,
  the marks or how the clips must line up, and where the units lie on the
  disc is the disc image's matter, not the BDMV folder's. The byte after
  number_of_angles is 0 as a whole: no public description says whether
  the final format splits it into more flags.

What bdmvkit refuses (a `BdmvError`, and nothing written), beyond the
checks the sections above name:

* a menu page of more than 255 buttons: each button is a button overlap
  group of its own, and a page counts them in `number_of_BOGs`, an 8-bit
  field (US 8,849,094 B2, FIG. 26);
* numbers past the width of their fields: a still time over 65535 s, a loop
  count below 0 or over 4294967295, a frame wider or higher than 65535
  pixels (or of no width), a subtitle picture placed past 65535, a frame
  rate code over 15, a button offset below 0;
* colours: a fill or outline that is not `#RRGGBB` (`#RRGGBBAA` is taken,
  its opacity left out), a picture's colour of fewer than four values or
  of values outside 0 to 255, more than 255 colours in a picture;
* a chapter time or loop point that is infinite or not a number;
* a playlist item whose chapters are not a range of the title's (from
  chapter 1 to the title's last);
* a language that is not three ASCII letters (ISO 639-2);
* a menu's default that is not one of its buttons;
* a program's `video` other than "1080", "720" and "2160", and a title's
  other than "1080", "1080p" and "720" (on a disc of 2160 lines, "2160");
* a transport rate of 0 or less, or over 6,000,000 bytes/s (on a disc of
  2160 lines, over 32 bits);
* on a disc of 2160 lines, a clip whose video is not HEVC, HDR10 in BT.709,
  and a transition that menus of SDR and of HDR10 share; HDR10 and BT.2020
  on any other disc;
* a clip whose picture times wrap around the 33-bit, 90 kHz clock;
* a still menu's picture that ffmpeg cannot decode (one frame of it is
  decoded before the menu is encoded: looped, it kept ffmpeg trying for
  ever);
* a title with more than 255 angles (number_of_angles is an 8-bit field;
  no public description gives a lower limit players keep to), an angle
  whose pictures do not start and end with angle 1's, an angle's clip
  without the title's sound and subtitle tracks, and a pop-up menu on a
  title with angles;
* a tail with more or fewer sound tracks than its title;
* a title of ready clips with a clip of its own, angles, a pop-up menu or
  pictures held until Next; a piece without its video, with buttons, with a
  stream twice, at a PID of another kind or that the clip does not have, with
  more or fewer tracks than the title, or of a time outside the clip;
* a ready clip that is not what its clip information counts, that does not
  end on a whole aligned unit (`cut_clip` over all of it makes one that does;
  bdmvkit's own discs before 0.13 have such clips), whose times start anew
  within it, that has no key frame where its map says one is, or that is of
  another kind than the disc (2160 lines or not);
* clip information that is damaged, and a part of a clip that is scrambled,
  out of sync or without program tables;
* a subtitle track to move that is cut off or no PGS track, or whose times
  would pass 32 bits;
* a clip in the folder the disc is written into, where another clip of the
  disc would be written over it before it is read;
* a menu, a transition or a title at a rate its kind of picture does not
  have;
* in a `disc.json`, what only a `Program` can have (above);
* a `disc.json` value of the wrong JSON type (a list where an object goes,
  a string where a number goes, a number with a fraction where a track
  number goes, `true` where a title number goes).

A clip that several titles, menus or transitions use is copied for each but
the last, so `write_program`, which moves clips, moves it once; an empty title
id works in every action (`chapter::2`).

To make a disc image of the folder, use
[udfkit](https://github.com/kajisho5/udfkit) (UDF 2.50):
`udfkit bluray out disc.iso --label MY_DISC`.

## Tests

```sh
python -m unittest discover -s tests -t .
```

The tests encode real clips, write a disc, and read it back with
**libbluray**, the library VLC, mpv and Kodi play Blu-ray with. They check:

* the titles and their lengths;
* the chapter positions;
* the video, audio and subtitle streams and their languages, up to 32
  sound tracks in one title;
* that a title with a track of forced subtitles starts with it selected and
  subtitles off, and that ffmpeg draws only the forced subtitles when asked
  for those alone;
* that running the disc from first play reaches the titles and chapters in
  order;
* that a menu's buttons, chosen and pressed with the remote's keys, start
  the titles, chapters, playlists and menus they link to, that a shuffled
  playlist plays each item once, and that a menu with a loop count goes on
  by itself;
* that a menu with a video and music plays again from its loop point, and
  that one with a loop count goes on by itself after playing that often;
* that a still menu with a video and music plays once, holds, and its
  buttons start the titles; and that a disc that does not use `still`
  gets the navigation files 0.8.0 wrote, byte for byte;
* that a pop-up menu opens over a playing title with the Pop-up Menu key and
  its buttons start another title or a chapter;
* that a title with angles has the angle block in its play items, each
  angle its own clip information with the streams of angle 1, and that
  libbluray reads the angle count, plays each angle's clip and, with the
  angle changed half way, goes on in the other clip at the same time;
  ffprobe reads every angle's clip and ffmpeg's Blu-ray reader decodes
  each angle (`tests/test_angles.py`);
* that a clip of any length ends on a whole aligned unit, with nothing that
  was in it changed, and that libbluray reads a title and its tail to the
  last packet; where a tail plays and where it does not
  (`tests/test_tail.py`);
* that titles of 1080p at 59.94 say so, with their own transport rate, and
  play in order (`tests/test_1080p.py`);
* that a disc of 2160 lines has version 0300, HEVC, each of its rates, its
  dynamic range and colour space as libbluray reads them back
  (`tests/test_uhd_layout.py`; a playlist's needs libbluray 1.5 or newer,
  which `BDMVKIT_LIBBLURAY=/path/to/libbluray.so` chooses), and that its
  menu is drawn and leads to a title and back (`tests/test_uhd_menu_plays.py`);
* that a disc that asks for none of these has the bytes 0.13.0 wrote
  (`tests/test_uhd_old_bytes.py`);
* that a clip used as it is, and its clip information, are the same bytes on
  the disc, that libbluray lists the streams chosen and plays the pieces one
  after the other, and that a menu's button leads into one
  (`tests/test_ready_clip.py`);
* that the pictures and sound of a part cut out of an MPEG-2 clip with open
  GOPs and of an H.264 clip with subtitles are the source's
  (`tests/test_cut_clip.py`), and that a subtitle track taken out of a clip
  and moved is the one that went in (`tests/test_pgs.py`);
* the commands every kind of action, title, playlist and menu turns into;
* that bad input stops with a `BdmvError` saying what is wrong
  (`tests/test_errors.py`).

The files' fixed bytes are checked as well.

## Rust implementation

`rust/` holds a second implementation of bdmvkit in Rust (standard library
only, no other crates), ported from bdmvkit's own Python source. It is
phase 3 of oncemore's Rust roadmap. Every command and every option of
the library functions they call is ported and checked byte for byte.

Ported: reading a clip back (`bdmvkit.m2ts`: `scan_m2ts`, the key frames
and the span of the pictures that the clip information and the chapter
marks are made from; `stream_pids`, the streams of the program map table;
`set_stream_types`, the streams retyped in place a piece at a time, with
the section CRC made again), the disc's navigation from a program
(`bdmvkit.nav.write_program` with what it uses: `bdmvkit.program`, the
titles, playlists, menus and their checks; `bdmvkit.clip`, the clip
information with its EP map, and `read_clpi`; `bdmvkit.cut`, a part of a
clip; `bdmvkit.playlist`, the playlists with their
chapter marks, stream tables, angle blocks and tails; `bdmvkit.hdmv`, the navigation commands,
`index.bdmv` and `MovieObject.bdmv`; `bdmvkit.uops` and
`bdmvkit.formats`), PGS subtitles (`bdmvkit.pgs`: `timeline`, `indexed`,
`palette`, `picture_palette`, `rle`, `write_sup` and `shift`, and `forced_flags`,
`decode` and `unrle`, which read a track back) and the Interactive
Graphics streams of menus (`bdmvkit.igs`: `ig_stream` with `quantize` and
`auto_nav`), the bit rate plan of a disc of sessions (`bdmvkit.plan`, the
`plan` command), and encoding and building (`bdmvkit.encode` and
`bdmvkit.disc`, the `encode` and `build` commands: the same ffmpeg and
ffprobe command lines, run in the same order, the menus' and pop-up menus'
clips, and the BDMV folder; `encode.encode_clip` with several sound
tracks, LPCM or copied sound, subtitle streams and an average bit rate,
and `Disc` with its forced subtitle track and `move`), with every refusal
and error of the Python code.

The Rust command `bdmvkit` takes `encode`, `build`, `plan`, `contract
[--json]` and `--version` as the Python command does, and commands for the ported layers, which
`tests/parity_cli.py` gives in Python by calling bdmvkit's own functions:
`scan CLIP.m2ts [--video-pid N]`, `pids CLIP.m2ts`, `retype CLIP.m2ts
PID TYPE [PID TYPE ...] [--chunk BYTES]`, `program SPEC.json OUT
[--move]` (a program written as JSON, its clips copied or moved into
`OUT/BDMV`), `sup SPEC.json OUT` (a subtitle track from cues of RGBA
frames or index pictures), `readsup FILE.sup` (a track read back), `ig
SPEC.json OUT` (a menu's buttons from RGBA pictures), `readclpi FILE.clpi`,
`cutclip CLIP.m2ts FILE.clpi FIRST END OUT.m2ts`, `shiftsup FILE.sup BY
OUT.sup`, `encodeclip
SPEC.json` (`encode.encode_clip` with every option) and `disc DISC.json OUT
[--move] [--fast]` (`build`, the clips moved with `--move`).
`tests/test_rust_parity.py` runs both on the same inputs, 1622 command
lines (clips made byte by byte, broken ones among them, and clips encoded
by bdmvkit with ffmpeg: 1080p and 1080i, AC-3, LPCM and DTS, 32 sound
tracks, subtitles, a menu and a pop-up menu; programs with titles,
chapters, playlists in order, random and shuffled, still and moving menus,
pop-up menus, transitions, titles with angles, tails, titles of 1080p at
59.94 and transport rates of their own, discs of 2160 lines, clips of every length
up to a whole aligned unit and every refusal of the checks; titles of clips
used as they are, parts cut out of a clip, clip information cut short and
changed byte by byte, and subtitle tracks moved; subtitle cues
close together, forced, empty, cut short, of many colours and of bad
colours; tracks cut and broken at every kind of segment, and one ffmpeg
read out of a clip; menus of buttons with and without their arrows, of
many colours, and their refusals; pictures ffmpeg drew; chapter lists as
text and as JSON, of every form and every mistake `plan` reads, with
their options; `encode` and `build` with ffmpeg and ffprobe wrappers that
log each call's arguments into a file compared like the others: sources
with and without sound at every frame rate, several sound tracks, LPCM,
copied sound, subtitle streams and average bit rates (x264 at an average
bit rate is not the same twice, so there the clip is compared by its
arguments), discs of titles, playlists, still, moving and musical menus and
pop-up menus, forced subtitles, angles, clips moved, every wrong JSON type of a
disc description, and their refusals and ffmpeg's errors), and checks that
they give the same bytes: every file written or changed, standard output
and the error messages.

```sh
cargo build --release --manifest-path rust/Cargo.toml   # rust/target/release/bdmvkit
cargo test --manifest-path rust/Cargo.toml
python rust/tools/bench.py --minutes 3                  # Python and Rust timed on one clip
```

Measured with `rust/tools/bench.py` (median of 5 runs; Linux x86_64, 4
CPUs, Intel Xeon @ 2.10GHz, Python 3.13):

| command | input | Python | Rust |
|---|---|---|---|
| `scan` | a 3-minute 1080p clip at 20 Mbit/s (456 MiB) | 0.45 s | 0.12 s |
| `retype` | the same clip, a copy retyped | 0.72 s | 0.16 s |
| `program` | one title of it, a chapter a minute | 0.40 s | 0.11 s |
| `sup` | 120 cues of HD text frames (ffmpeg's drawtext) | 11.84 s | 0.95 s |
| `ig` | 8 buttons of 400 x 100, three states of many colours | 1.35 s | 0.11 s |
| `plan` | 1000 sessions on a BD-25, below their floors | 0.11 s | 0.01 s |
| `encode` | a 30-second 1080p source, `--fast` | 5.58 s | 5.42 s |
| `build` | the 3-minute clip as a title, a menu of 4 buttons, `--fast` | 1.89 s | 1.53 s |

The Python code looks only at the packets that start a PES packet, so both
spend much of their time on the clip reading the file; on the pictures the
Python code works a pixel at a time. A plan takes Python little more than
its start-up. `encode` and `build` spend their time in ffmpeg, the same in
both.

The Python package is still the one released to PyPI and the one oncemore
uses; the Rust crate is not published.

## Support

bdmvkit is free and stays free. If it saves you time, you can support its
development through [GitHub Sponsors](https://github.com/sponsors/kajisho5)
(the **Sponsor** button at the top of this repository). Bug reports help just
as much: [Issues](https://github.com/kajisho5/bdmvkit/issues).

The logo, colours and writing rules: [docs/DESIGN.md](docs/DESIGN.md).

## License

GNU Lesser General Public License, version 3 or later. See
[COPYING.LESSER](COPYING.LESSER) and [COPYING](COPYING). You may use
bdmvkit in programs under any license. Changes to bdmvkit itself stay under
the LGPL.
