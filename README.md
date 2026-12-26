# Minecraft Optimizer

A Windows program that finds what is slowing your Fabric Minecraft down and fixes it. It reads your mods, settings, logs and PC, shows you each change with the reason, and applies the ones you leave ticked. You can undo all of it.

## Get it

You need Windows 10 or 11 (64-bit). Nothing else has to be installed.

1. Download `Minecraft.Optimizer.zip` from [Releases](https://github.com/Adnan-Khairullah/minecraft-optimizer/releases/latest).
2. Right-click it and choose **Extract All**.
3. Close Minecraft and your launcher.
4. Open **Minecraft Optimizer**, untick anything you don't want, and press **Apply**.

Windows may say "Windows protected your PC", because the program has no paid signature. Choose **More info**, then **Run anyway**. If you'd rather not trust the download, [build it yourself](#build-it-yourself).

## How much it helps

These numbers come from one gaming laptop (i7-14650HX, RTX 4060 Laptop, 16 GB RAM) with about 70 mods on Minecraft 26.3, standing still in the same world:

| | Before | After |
|---|---|---|
| No shaders | 143 FPS | 394 FPS |
| Shaders on | 72 FPS | 95 FPS |

Most of that gain came from one clash between Distant Horizons, C2ME and Chunky. Your result depends on what is wrong with your setup, and it can be a lot smaller. [docs/performance.md](docs/performance.md) has all old and new times, and what wasn't measured.

## Which versions work

| | Support |
|---|---|
| **Prism Launcher** | Everything, including memory and Java settings |
| **Official launcher, CurseForge, Modrinth App, ATLauncher** | Mods and settings. Memory is shown as a value for you to type in |
| **Fabric** | Every Minecraft version it exists for (1.14 and newer). Suggests performance mods built for your exact version |
| **No mod loader** | Settings and advice only |
| **Forge, NeoForge, Quilt** | Not supported. These instances don't show up in the list |

Scanning, applying and undoing were tested with real mod downloads on 15 versions from 1.14.4 to 26.3. The game itself was started with the suggested mods on 1.21.10 and 26.3 only.

On 1.14 and 1.15, suggested mods start unticked. Add them one at a time there.

## What it changes

- **Settings:** `options.txt`, Sodium, Iris shader packs, Distant Horizons, C2ME and Streams Reflowing.
- **Memory and Java:** picks values for your RAM and Java version, and checks that your Java accepts them.
- **Mods:** adds missing performance mods from Modrinth. Each download is checked against Modrinth's checksum and your other mods. If something is missing or clashes, the mod is left out and you're told why.
- **Mods that cost FPS:** may be switched off by renaming them to `.jar.disabled`. They are never deleted.

Windows settings are never touched. What it finds there is shown as advice.

## Undo

**Undo last changes** puts the old values back and takes the added mods out. Anything you changed yourself since then stays. Copies of the old files are in `Minecraft Optimizer backups` in your user folder, so they survive deleting or updating the program.

## Privacy

The program's page can only be reached from your own PC. To look up mods, it sends Modrinth the fingerprints of your mod files, the game version and the mod loader. The program sends nothing else.

## If something goes wrong

- **It can't find your game:** it only lists Fabric and unmodded ones. If yours is one of those, choose "Open another folder" at the top left and pick the folder that contains `mods`.
- **Apply says to close a program:** Minecraft and launchers overwrite these files when they close, so they have to be shut first.
- **The game won't start afterwards:** press **Undo last changes**, then apply fewer mods at a time.
- **"Something went wrong":** the details are in `log.txt` in the backups folder.

## Build it yourself

You need Python 3.10. There are no packages to install.

```powershell
python app.py              # run it from source
python -m unittest         # run the tests, no internet needed
python build.py            # test, then make dist/Minecraft Optimizer.zip
```

The zip needs Edge (part of Windows) or Chrome for its window, and `build.py` uses the C# compiler that comes with Windows.

[docs/architecture.md](docs/architecture.md) explains how the parts fit together. Changes are listed in [CHANGELOG.md](CHANGELOG.md).

## License

[MIT](LICENSE). The download also contains Python, which has [its own license](https://docs.python.org/3.10/license.html).

This is not an official Minecraft product, and it isn't approved by or connected to Mojang or Microsoft.
