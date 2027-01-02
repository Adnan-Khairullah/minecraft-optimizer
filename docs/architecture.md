# How it works

```
Minecraft Optimizer.exe  (launcher.cs)
  └─ runtime/pythonw.exe app/app.py      a private copy of Python
       ├─ web server on 127.0.0.1        app.py
       │    ├─ scan, apply, undo         optimizer.py
       │    └─ tests in a copy           lab.py
       └─ Edge or Chrome window, or Firefox tab    index.html
```

| File | Job |
|---|---|
| `launcher.cs` | Starts the packed Python and shows a message if that fails |
| `app.py` | Local web server, and the window it is shown in |
| `optimizer.py` | Everything that reads or changes the PC. Can be used without the page |
| `lab.py` | Auto-tune and bad mod finder |
| `framelog/FrameLog.java` | Counts frames inside the test game. `framelog.jar` is its built form |
| `index.html` | The page |
| `build.py` | Runs the tests, then makes the program folder and the zip |

## A scan

1. `open_instance` works out the game version and mod loader from Prism's files, CurseForge's file, the game log or the launcher's version name. It refuses any loader but Fabric.
2. `read_mods` opens each jar and reads its id, version and needs.
3. `read_pc` asks Windows for the hardware. `read_logs` looks at recent sessions and crashes.
4. The `*_rules` functions turn all that into findings. `WANTED` is the list of performance mods, where `a|b` means "b if a has no build for this version".

## Applying and undoing

Mods are downloaded together, each file once, but checked and moved into `mods` one by one. A mod that fails its check doesn't stop the others.

The page sends only the ids of ticked findings. The server looks up the actual edits in its own last scan, so a page can never make it write something else.

`record.json` is saved in the backup folder before the first real file changes. Each edit stores the old and new value. Undo restores a value only if it still equals the new one, which is how your own later changes survive.

Settings files are edited one value at a time, never rewritten, so comments and unknown settings stay as they were.

## Tests in a copy

`Copy` in `lab.py` copies the instance to a folder named `optimizer-test` next to it, without worlds, crash reports and caches. Prism starts it with `--launch`, and stays open between tests: it signs in to Minecraft at every start, and Minecraft refuses after about 20 sign-ins in half an hour. The folder holds a marker file, and only a folder with that marker is ever deleted.

**Entering the world.** The copied world gets a small data pack. It turns the player into a spectator, waits 20 seconds for the land to load, stands still for 15, then flies 600 blocks in a straight line for 30. It writes a line to the game's log at each stage, so the program knows which frames belong to which. Every flight starts from a fresh copy of the world, so all of them load the same land.

**Counting frames.** `framelog.jar` is a Java agent that adds one call to the function that shows a finished picture: `glfwSwapBuffers` in older versions, `SDL_GL_SwapWindow` from 26.3, `vkQueuePresentKHR` with Vulkan. Minecraft has a frame counter of its own, but not in older versions, and it only gives one number per second.

**Deciding.** Auto-tune measures the unchanged game twice. The difference between the two, but at least 4%, is what an idea has to beat. The score counts standing still and flying equally, and the slowest 1% of frames half as much as the average.

**Finding a bad mod.** Mods named in the crash report are tried first. If that doesn't settle it, the list is halved each time, with every mod's libraries kept on. Clashing pairs are found the same way.

To rebuild the agent after changing it, compile it with `--release 8` against Fabric's `asm.jar` and pack it with `Premain-Class: FrameLog` in the manifest.

## Safety

- The server listens on `127.0.0.1`, checks the `Host` header, and needs a random token that only its own page has. Other websites can't use it.
- Mods are downloaded only from `cdn.modrinth.com` and must match Modrinth's SHA-512 checksum.
- Nothing is applied or undone while Minecraft or Prism is open. Other launchers aren't noticed.

## Known limits

- If a mod renames a setting, its rule is skipped without a message.
- The list of mods is fixed. A new performance mod has to be added to `WANTED`.
