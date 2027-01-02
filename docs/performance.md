# Old and new times

All numbers are from one gaming laptop: i7-14650HX (16 cores), RTX 4060 Laptop held to 80 W, 16 GB RAM, Windows 11, 1920x1080. Yours will differ.

## Minecraft

Minecraft 26.3 with Fabric and about 70 mods, standing still in the same world. Each row is an average from the game's own frame counter, recorded with Java Flight Recorder.

| | Old | New | Change |
|---|---:|---:|---:|
| No shaders | 143 FPS | 394 FPS | 2.8x |
| No shaders, while land loads | 140 FPS | 364 FPS | 2.6x |
| Shaders on | 72 FPS | 95 FPS | 1.3x |
| Shaders on, while land loads | 60 FPS | 93 FPS | 1.6x |
| Longest pause for memory cleaning | 48 ms | under 0.1 ms | |

The shader rows also include a lower preset of the pack (Complementary Unbound on Medium), so part of that gain is paid for in looks.

### Where the gain came from

The first set of changes, made of settings and mods that sound sensible, gave **nothing**: 136 FPS before, 136 after. A recording then showed the processor about 80% busy with Distant Horizons. It raises its thread count to match C2ME, and with Chunky installed it never goes below its own default.

| Step | FPS |
|---|---:|
| Old | 143 |
| Limit the threads of Distant Horizons and C2ME, plus the other settings and mods | 219 |
| Also switch Chunky off | 342 |
| Everything, applied by the finished program | 394 |

If you don't use those three mods together, expect a much smaller gain.

### What each setting costs

Measured by auto-tune on the same PC with the changes above already applied. The slowest moments are the slowest 1% of frames.

| | Standing still | Flying over new land | Slowest moments while flying |
|---|---:|---:|---:|
| Shaders on, view distance 8 | 96 FPS | 89 FPS | 35 FPS |
| View distance 6 | 104 FPS | 108 FPS | 58 FPS |
| Shaders off | 349 FPS | 287 FPS | 86 FPS |
| G1 instead of ZGC as Java's memory cleaner | 96 FPS | 86 FPS | 23 FPS |

### Not measured

FPS in fights and on servers, and any PC other than this one. The old settings were never measured while flying.

## The program itself

| What you wait for | Old | New | Change |
|---|---:|---:|---:|
| Starting the program | 2.8 s | 0.8 s | 3.7x |
| First scan, 75 mods | 2.7 s | 1.7 s | 1.6x |
| Scan again | 2.2 s | 1.1 s | 2x |
| Scan and add 16 mods | 12.4 s | 5.4 s | 2.3x |
| Check whether the game is running (every 5 s) | 625 ms | 6 ms | about 100x |

Every version gave the same result as the old one. Medians: 14 runs for starting, 3 for adding mods. Adding mods depends mostly on your internet connection.

### What made the difference

| Change | Why it was slow |
|---|---|
| Claim the port, and look for another copy only if it is taken | Windows needs 2 seconds to report that nobody answers on a free port |
| Unpack the mods inside a mod once | They were unpacked again at every backwards jump in the file |
| Ask Windows only for the values that are used | The full processor report is slow |
| Find the running game through the Windows API | Every check started PowerShell |
| Remember mods that haven't changed | "Scan again" read every file again |
| Use the mod details the scan already has | They were requested a second time |
| Download mods together | They came one at a time |
| Download each file once | Several mods need Fabric API, so it was downloaded up to 4 times |

The last one is worth about a second. It was clearly faster when compared directly (6.8 s to 5.1 s), but within the noise of the final run. It stays because it also saves data.

What is left of a scan is mostly waiting: about 0.75 s for Modrinth and about 1 s for Windows to describe the PC.
